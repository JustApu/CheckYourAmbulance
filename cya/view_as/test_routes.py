"""Required route-mark and route-behaviour coverage for view-as (SPEC TEN-15, issue #414)."""

import asyncio
import re
import uuid
from collections import Counter
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode, urlsplit

from asgiref.testing import ApplicationCommunicator
from channels.routing import URLRouter
from channels.sessions import SessionMiddlewareStack
from django.conf import settings
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.db import connections, transaction
from django.test import RequestFactory, override_settings
from django.urls import URLPattern, URLResolver, get_resolver, resolve, reverse

from cya.accounts.models import Organization
from cya.authorization.persistence import current_role_codes
from cya.authorization.roles import grant_initial_crew
from cya.checklists.models import Vehicle
from cya.live_updates.groups import vehicle_group, view_as_group
from cya.live_updates.routing import websocket_urlpatterns
from cya.routing import troubleshoot
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import RoutingAuditEvent, RoutingAuditOutbox
from cya.routing.test_troubleshoot_scope import ScopeCase
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings
from cya.view_as.context import ViewAsContext, from_access
from cya.view_as.middleware import ViewAsASGIMiddleware, ViewAsMiddleware
from cya.view_as.routes import (
    READABLE,
    READABLE_ROUTE_NAMES,
    REFUSED,
    ROUTE_MARKS,
    ROUTES_WITHOUT_SUCCESS_FIXTURES,
    URL_ROUTE_NAMES,
    WEBSOCKET_ROUTE_NAMES,
    mark_websocket_route,
    route_is_readable,
)

UUID = "00000000-0000-4000-8000-000000000001"
READABLE_URL_ROUTE_NAMES = READABLE_ROUTE_NAMES - WEBSOCKET_ROUTE_NAMES
NON_READ_METHODS = ("OPTIONS", "POST", "PUT", "PATCH", "DELETE", "TRACE", "CONNECT")
ROUTE_PARAMS = {
    "action": "open",
    "fmt": "csv",
    "kind": "kit",
}
ROUTE_QUERY = {
    "api-deficiency-assignment": {"as_of": "2026-12-05T12:00:00Z"},
    "api-deficiency-dependency": {"as_of": "2026-12-05T12:00:00Z"},
    "api-deficiency-suggestions": {"vehicle_id": UUID},
    "fleet-readiness": {"as_of": "2026-12-05T12:00:00Z"},
    "fleet-readiness-panel": {"as_of": "2026-12-05T12:00:00Z"},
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
        "home",
        "fleet-readiness",
        "fleet-readiness-panel",
        "inspection-vehicle",
        "inspection-deficiency-report",
        "status-vehicle",
        "status-vehicle-panel",
        "deficiency-verification-items",
        "api-seal-scope",
        "api-vehicle-checklist",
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


def _route_path(name, pattern):
    path = reverse(name, kwargs=_route_kwargs(pattern))
    query = ROUTE_QUERY.get(name)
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
        self.assertTrue(ROUTES_WITHOUT_SUCCESS_FIXTURES <= URL_ROUTE_NAMES)
        self.assertTrue(ROUTES_WITHOUT_SUCCESS_FIXTURES.isdisjoint(READABLE_ROUTE_NAMES))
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
    """Run every readable URL GET as an open access targeting each of the four roles."""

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
        super().setUp()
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
        self.routes = dict(_named_routes())
        self.assertEqual(set(self.routes), URL_ROUTE_NAMES)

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
                for route_name in sorted(READABLE_URL_ROUTE_NAMES):
                    pattern = self.routes[route_name]
                    url = _route_path(route_name, pattern)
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
                            response = client.get(url, follow=False)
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
            finally:
                troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
                session = client.session
                session.pop("_cya_test_view_as_context", None)
                session.save()
                client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
        self.assertEqual(
            successful_routes,
            set(READABLE_URL_ROUTE_NAMES),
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
