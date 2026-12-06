import asyncio
import copy
import io
import os
import tempfile
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import mock

from django.db import DatabaseError
from django.http import FileResponse, HttpRequest, HttpResponse
from django.test import SimpleTestCase

from cya.core.middleware import HeadAsGetMiddleware
from cya.view_as.context import ViewAsContext, ViewAsRefused, bind, current, from_access
from cya.view_as.effects import install
from cya.view_as.middleware import ViewAsASGIMiddleware, ViewAsMiddleware


def context():
    return ViewAsContext(*(str(uuid.uuid4()) for _ in range(4)))


class Session(dict):
    modified = False


class ViewAsMiddlewareTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        install()
        # These tests have no database: the per-request log (#417) is covered end to end in
        # cya.view_as.test_resolver, so it is stubbed here.
        cls._record_request = mock.patch("cya.routing.troubleshoot.record_request")
        cls.record_request = cls._record_request.start()

    @classmethod
    def tearDownClass(cls):
        cls._record_request.stop()
        super().tearDownClass()

    def test_context_preserves_administrator_and_target_as_distinct_identities(self):
        values = [str(uuid.uuid4()) for _ in range(4)]
        access = SimpleNamespace(
            pk=values[0],
            administrator_id=values[1],
            scope_ids=[values[2]],
            agency_id=values[3],
            scope_kind="VIEW_AS",
        )

        view_context = from_access(access, values[1])

        self.assertEqual(view_context.access_id, values[0])
        self.assertEqual(view_context.administrator_id, values[1])
        self.assertEqual(view_context.target_user_id, values[2])
        self.assertNotEqual(view_context.administrator_id, view_context.target_user_id)
        with self.assertRaises(ValueError):
            from_access(access, str(uuid.uuid4()))

    def request(self, method="GET"):
        request = HttpRequest()
        request.method = method
        request.cya_view_as_context = context()
        request.resolver_match = SimpleNamespace(view_name="web-manifest")
        request.session = Session({"existing": "value"})
        return request

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_non_read_method_is_audited_before_application(self, _atomic, record_change):
        called = False

        def application(_request):
            nonlocal called
            called = True
            return HttpResponse("view")

        request = self.request("POST")
        response = ViewAsMiddleware(application)(request)

        self.assertEqual(response.status_code, 403)
        self.assertFalse(called)
        self.assertEqual(request.session, {"existing": "value"})
        record_change.assert_called_once()
        kwargs = record_change.call_args.kwargs
        self.assertEqual(kwargs["action"], "VIEW_AS_DENIED")
        self.assertEqual(kwargs["reason_code"], "METHOD_NOT_READ_ONLY")
        self.assertEqual(kwargs["new"]["access_id"], request.cya_view_as_context.access_id)

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_session_item_mutations_are_refused_and_audited(self, _atomic, record_change):
        from cya.view_as.middleware import ReadOnlySession

        with bind(context()):
            session = ReadOnlySession(Session({"existing": "value"}))
            with self.assertRaises(ViewAsRefused):
                session["new"] = "value"
            with self.assertRaises(ViewAsRefused):
                del session["existing"]

        self.assertEqual(
            [call.kwargs["reason_code"] for call in record_change.call_args_list],
            ["SESSION_WRITE", "SESSION_WRITE"],
        )

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_the_backing_session_cannot_be_reached(self, _atomic, record_change):
        # #433 Codex finding: the wrapper's backing session was reachable as _session, so a
        # view could change it and save() it before the middleware restored it.
        from cya.view_as.middleware import ReadOnlySession

        with bind(context()):
            session = ReadOnlySession(Session({"existing": "value"}))
            for name in ("_session", "_ReadOnlySession__backing", "asave", "aset", "create"):
                with self.subTest(name=name), self.assertRaises(ViewAsRefused):
                    getattr(session, name)
            for name in ("__dict__", "__getstate__", "__reduce__", "__reduce_ex__", "__slots__"):
                with self.subTest(name=name), self.assertRaises(ViewAsRefused):
                    getattr(session, name)
            with self.assertRaises(ViewAsRefused):
                copy.copy(session)
            self.assertEqual(len(session), 1)
            self.assertIn("existing", session)
            self.assertEqual(session, {"existing": "value"})
            self.assertEqual(session.get("existing"), "value")
            self.assertEqual(dict(session.items()), {"existing": "value"})
            self.assertFalse(session.modified)

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_a_view_cannot_save_the_backing_session(self, _atomic, record_change):
        request = self.request()
        backing = request.session
        backing.save = mock.Mock()

        def application(current_request):
            real = current_request.session._session
            real["target-preference"] = "changed"
            real.save()
            return HttpResponse("page")

        response = ViewAsMiddleware(application)(request)

        self.assertEqual(response.status_code, 403)
        backing.save.assert_not_called()
        self.assertEqual(request.session, {"existing": "value"})
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "SESSION_WRITE")

    @mock.patch("django.urls.resolve", return_value=SimpleNamespace(view_name="admin:overview"))
    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_early_http_refusal_resolves_route_name(self, _atomic, record_change, _resolve):
        request = self.request("POST")
        request.resolver_match = None
        response = ViewAsMiddleware(lambda _request: HttpResponse("unreachable"))(request)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(record_change.call_args.kwargs["new"]["route_name"], "admin:overview")

    @mock.patch("cya.view_as.context._audit_refusal")
    def test_http_async_refusal_is_audited_after_application_unwinds(self, audit_refusal):
        from cya.view_as.context import guard_effect

        inside_application = False

        async def refuse_in_async_task():
            guard_effect("ASYNC_HTTP_EFFECT")

        def application(_request):
            nonlocal inside_application
            inside_application = True
            try:
                with self.assertRaises(ViewAsRefused):
                    asyncio.run(refuse_in_async_task())
            finally:
                inside_application = False
            return HttpResponse("caught refusal")

        def assert_outside_application(frame, reason_code):
            self.assertFalse(inside_application)
            self.assertEqual(reason_code, "ASYNC_HTTP_EFFECT")

        audit_refusal.side_effect = assert_outside_application
        response = ViewAsMiddleware(application)(self.request())
        self.assertEqual(response.status_code, 403)
        audit_refusal.assert_called_once()

    @mock.patch("cya.view_as.context._audit_refusal")
    def test_http_refusal_audit_runs_after_request_lease_unwinds(self, audit_refusal):
        from contextlib import contextmanager

        from cya.view_as.context import guard_effect

        lease_active = False

        @contextmanager
        def request_lease():
            nonlocal lease_active
            lease_active = True
            try:
                yield
            finally:
                lease_active = False

        def application(_request):
            with request_lease():
                guard_effect("LEASED_HTTP_EFFECT")

        def assert_after_lease(frame, reason_code):
            self.assertFalse(lease_active)
            self.assertEqual(reason_code, "LEASED_HTTP_EFFECT")

        audit_refusal.side_effect = assert_after_lease
        response = ViewAsMiddleware(application)(self.request())
        self.assertEqual(response.status_code, 403)
        audit_refusal.assert_called_once()

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_session_write_is_denied_restored_and_context_is_cleared(self, _atomic, record_change):
        request = self.request()

        def application(current_request):
            self.assertIsNotNone(current())
            current_request.session["target-preference"] = "changed"
            return HttpResponse("page")

        response = ViewAsMiddleware(application)(request)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(request.session, {"existing": "value"})
        self.assertIsNone(current())
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "SESSION_WRITE")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_session_flush_is_refused_before_it_can_delete(self, _atomic, record_change):
        request = self.request()
        response = ViewAsMiddleware(lambda current_request: current_request.session.flush())(
            request
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(request.session, {"existing": "value"})
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "SESSION_WRITE")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_database_read_only_write_is_audited_and_page_fails_closed(
        self, _atomic, record_change
    ):
        request = self.request()

        def application(_request):
            raise DatabaseError(1792, "read only transaction")

        response = ViewAsMiddleware(application)(request)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "AGENCY_STATE_WRITE")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_read_only_write_remains_denied_if_the_view_catches_it(self, _atomic, record_change):
        from cya.routing.context import _view_as_read_only_execute

        request = self.request()

        def application(_request):
            def fail_write(*_args):
                raise DatabaseError(1792, "read only")

            try:
                _view_as_read_only_execute(fail_write, "UPDATE", None, False, None)
            except ViewAsRefused:
                pass
            return HttpResponse("view caught the write failure")

        response = ViewAsMiddleware(application)(request)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "AGENCY_STATE_WRITE")

    @mock.patch("cya.routing.audit.record_change", side_effect=RuntimeError("offline"))
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_audit_failure_fails_closed_and_context_is_cleared(self, _atomic, _record_change):
        request = self.request("PATCH")
        response = ViewAsMiddleware(lambda _request: HttpResponse("unreachable"))(request)

        self.assertEqual(response.status_code, 503)
        self.assertIsNone(current())

    def test_context_is_bound_only_during_the_request(self):
        request = self.request()
        response = ViewAsMiddleware(lambda _request: HttpResponse(str(current() is not None)))(
            request
        )

        self.assertEqual(response.content, b"True")
        self.assertIsNone(current())

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_named_file_from_a_readable_route_is_closed_and_refused(self, _atomic, record_change):
        for as_attachment in (True, False):
            with self.subTest(as_attachment=as_attachment):
                stream = io.BytesIO(b"synthetic file")
                request = self.request()

                def application(_request, stream=stream, as_attachment=as_attachment):
                    return FileResponse(
                        stream, as_attachment=as_attachment, filename="synthetic.txt"
                    )

                response = ViewAsMiddleware(application)(request)

                self.assertEqual(response.status_code, 403)
                self.assertTrue(stream.closed)
                self.assertEqual(
                    record_change.call_args.kwargs["reason_code"],
                    "FILE_DOWNLOAD_NOT_READ_ONLY",
                )
                self.assertEqual(
                    record_change.call_args.kwargs["new"]["route_name"], "web-manifest"
                )

    def test_head_is_safe_get_and_context_is_cleared(self):
        request = self.request("HEAD")
        methods = []

        def view(current_request):
            methods.append(current_request.method)
            self.assertIsNotNone(current())
            return HttpResponse("page")

        response = HeadAsGetMiddleware(ViewAsMiddleware(view))(request)

        self.assertEqual(methods, ["GET"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(request.method, "HEAD")
        self.assertIsNone(current())

    def test_context_is_cleared_when_application_raises(self):
        request = self.request()

        def fail(_request):
            self.assertIsNotNone(current())
            raise ValueError("application failed")

        with self.assertRaises(ValueError):
            ViewAsMiddleware(fail)(request)
        self.assertIsNone(current())
        self.assertEqual(request.session, {"existing": "value"})

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_websocket_context_isolated_and_refusal_audited(self, _atomic, record_change):
        sent = []
        called = False

        async def app(_scope, _receive, send):
            nonlocal called
            called = True
            self.assertIsNotNone(current())
            from cya.view_as.context import guard_effect

            try:
                guard_effect("CHANNEL_LAYER_WRITE")
            except ViewAsRefused:
                pass
            await send({"type": "websocket.accept"})

        async def run():
            async def send(message):
                sent.append(message)

            await ViewAsASGIMiddleware(app)(
                {
                    "type": "websocket",
                    "cya_view_as_context": context(),
                    "cya_view_as_route_name": "vehicle-live",
                },
                lambda: None,
                send,
            )

        asyncio.run(run())

        self.assertEqual(sent, [{"type": "websocket.close", "code": 4403}])
        self.assertTrue(called)
        self.assertIsNone(current())
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "CHANNEL_LAYER_WRITE")
        self.assertEqual(record_change.call_args.kwargs["new"]["route_name"], "vehicle-live")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_websocket_refusal_is_audited_and_closes_before_consumer_returns(
        self, _atomic, record_change
    ):
        sent = []

        async def app(_scope, _receive, send):
            from cya.view_as.context import guard_effect

            try:
                guard_effect("CHANNEL_LAYER_WRITE")
            except ViewAsRefused:
                pass
            await asyncio.Event().wait()

        async def run():
            async def send(message):
                sent.append(message)

            await ViewAsASGIMiddleware(app)(
                {"type": "websocket", "cya_view_as_context": context()},
                lambda: None,
                send,
            )

        asyncio.run(run())

        self.assertEqual(sent, [{"type": "websocket.close", "code": 4403}])
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "CHANNEL_LAYER_WRITE")

    @mock.patch("cya.view_as.context._audit_refusal")
    def test_sync_websocket_refusal_is_audited_after_request_lease(self, audit_refusal):
        from contextlib import contextmanager

        from asgiref.sync import sync_to_async

        from cya.view_as.context import guard_effect

        lease_active = False
        sent = []

        @contextmanager
        def request_lease():
            nonlocal lease_active
            lease_active = True
            try:
                yield
            finally:
                lease_active = False

        def audit_after_lease(_frame, reason_code):
            self.assertFalse(lease_active)
            self.assertEqual(reason_code, "SYNC_WEBSOCKET_EFFECT")

        audit_refusal.side_effect = audit_after_lease

        def refusing_sync_work():
            with request_lease():
                with self.assertRaises(ViewAsRefused):
                    guard_effect("SYNC_WEBSOCKET_EFFECT")

        async def app(_scope, _receive, _send):
            await sync_to_async(refusing_sync_work, thread_sensitive=True)()
            await asyncio.Event().wait()

        async def run():
            async def send(message):
                sent.append(message)

            await ViewAsASGIMiddleware(app)(
                {"type": "websocket", "cya_view_as_context": context()},
                lambda: None,
                send,
            )

        asyncio.run(run())

        self.assertEqual(sent, [{"type": "websocket.close", "code": 4403}])
        audit_refusal.assert_called_once()

    def test_external_websocket_task_cancellation_propagates(self):
        async def run():
            started = asyncio.Event()
            cleaned = asyncio.Event()

            async def app(_scope, _receive, _send):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaned.set()

            async def send(_message):
                pass

            task = asyncio.create_task(
                ViewAsASGIMiddleware(app)(
                    {"type": "websocket", "cya_view_as_context": context()},
                    lambda: None,
                    send,
                )
            )
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(cleaned.is_set())

        asyncio.run(run())

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_view_as_live_membership_requires_target_allowed_group(self, _atomic, record_change):
        from cya.view_as.live import subscribe, unsubscribe

        sent = []
        channel_layer = SimpleNamespace(group_add=mock.AsyncMock(), group_discard=mock.AsyncMock())
        view_context = context()
        scope = {
            "type": "websocket",
            "cya_view_as_context": view_context,
            "cya_view_as_groups": {"vehicle.allowed"},
            "cya_view_as_route_name": "vehicle-live",
        }

        async def app(_scope, _receive, send):
            await subscribe(scope, channel_layer, "vehicle.allowed", "channel")
            await unsubscribe(scope, channel_layer, "vehicle.allowed", "channel")
            with self.assertRaises(ViewAsRefused):
                await subscribe(scope, channel_layer, "vehicle.forbidden", "channel")
            await asyncio.Event().wait()

        async def run():
            async def send(message):
                sent.append(message)

            await ViewAsASGIMiddleware(app)(scope, lambda: None, send)

        asyncio.run(run())

        channel_layer.group_add.assert_awaited_once_with("vehicle.allowed", "channel")
        channel_layer.group_discard.assert_awaited_once_with("vehicle.allowed", "channel")
        self.assertEqual(sent, [{"type": "websocket.close", "code": 4403}])
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "CHANNEL_LAYER_WRITE")

    def test_configured_shared_store_is_an_internal_network_target(self):
        from django.core.exceptions import ImproperlyConfigured

        from cya.view_as.effects import (
            _infrastructure_targets,
            _network_target,
            _shared_store_unix_path,
        )

        self.assertEqual(_network_target("[::1]", 6379), ("::1", "6379"))
        with self.settings(
            CYA_SHARED_STORE_URL="redis://127.0.0.1:6381/0",
            CYA_SHARED_STORE_PASSWORD="secret",
        ):
            self.assertIn(("127.0.0.1", "6381"), _infrastructure_targets())
            self.assertIsNone(_shared_store_unix_path())
        with self.settings(
            CYA_SHARED_STORE_URL="unix:///run/cya/redis.sock",
            CYA_SHARED_STORE_PASSWORD="secret",
        ):
            self.assertEqual(_shared_store_unix_path(), "/run/cya/redis.sock")
        with self.settings(
            CYA_SHARED_STORE_URL="redis://store.example.org:6379/0",
            CYA_SHARED_STORE_PASSWORD="secret",
        ):
            with self.assertRaises(ImproperlyConfigured):
                _infrastructure_targets()

    def test_agency_context_forces_a_new_read_only_connection(self):
        from unittest.mock import MagicMock

        from django.db import DEFAULT_DB_ALIAS, connections

        from cya.routing import names
        from cya.routing.context import use_agency

        view_context = context()
        agency_connection = MagicMock()
        original = connections[DEFAULT_DB_ALIAS]
        with bind(view_context):
            with mock.patch(
                "cya.routing.context._agency_connection", return_value=agency_connection
            ) as make:
                with use_agency(view_context.agency_id):
                    self.assertEqual(current().agency_id, view_context.agency_id)
                make.assert_called_once_with(
                    names.database_name(view_context.agency_id), read_only=True
                )
        self.assertIs(connections[DEFAULT_DB_ALIAS], original)

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_agency_mismatch_is_audited_and_refused(self, _atomic, record_change):
        from cya.routing.context import use_agency

        view_context = context()
        with bind(view_context):
            with self.assertRaises(ViewAsRefused):
                with use_agency(str(uuid.uuid4())):
                    self.fail("mismatched agency reached a connection")
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "AGENCY_SELECTION_MISMATCH")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_file_and_temporary_file_writes_are_refused(self, _atomic, record_change):
        with bind(context()):
            with self.assertRaises(ViewAsRefused):
                open("view-as-must-not-create.txt", "w", encoding="utf-8")
            with self.assertRaises(ViewAsRefused):
                tempfile.NamedTemporaryFile()

        self.assertEqual(
            [call.kwargs["reason_code"] for call in record_change.call_args_list],
            ["FILE_WRITE", "TEMP_FILE_WRITE"],
        )

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_descriptor_and_metadata_file_mutations_are_refused(self, _atomic, record_change):
        attempts = [
            ("writev", (-1, [])),
            ("pwrite", (-1, b"x", 0)),
            ("ftruncate", (-1, 0)),
            ("fchmod", (-1, 0o600)),
            ("chmod", ("view-as-path", 0o600)),
            ("link", ("view-as-source", "view-as-link")),
            ("symlink", ("view-as-target", "view-as-link")),
            ("utime", ("view-as-path", None)),
        ]
        with bind(context()):
            for name, args in attempts:
                if hasattr(os, name):
                    with self.subTest(operation=name), self.assertRaises(ViewAsRefused):
                        getattr(os, name)(*args)

        self.assertEqual(
            [call.kwargs["reason_code"] for call in record_change.call_args_list],
            ["FILE_WRITE"] * sum(hasattr(os, name) for name, _args in attempts),
        )

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_file_io_and_fd_open_writes_are_refused(self, _atomic, record_change):
        with bind(context()):
            with self.assertRaises(ViewAsRefused):
                io.FileIO("view-as-path", "w")
            with self.assertRaises(ViewAsRefused):
                os.fdopen(-1, "w")

        self.assertEqual(
            [call.kwargs["reason_code"] for call in record_change.call_args_list],
            ["FILE_WRITE", "FILE_WRITE"],
        )

    def test_file_io_type_checks_still_match_open_file_objects(self):
        with bind(context()):
            with open(__file__, "rb") as handle:
                self.assertIsInstance(handle.raw, io.FileIO)

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_sql_cannot_disable_agency_read_only_mode(self, _atomic, record_change):
        from cya.routing.context import _view_as_read_only_execute

        executed = False

        def execute(*_args):
            nonlocal executed
            executed = True

        with bind(context()):
            for statement in (
                "SET SESSION TRANSACTION READ WRITE",
                "START TRANSACTION READ WRITE",
                "SET @@SESSION.tx_read_only = 0",
                "/*!100000 SET SESSION TRANSACTION READ WRITE */",
                "/*M!100100 SET @@SESSION.tx_read_only = 0 */",
                "CREATE TEMPORARY TABLE view_as_rows (id INT)",
                "INSERT INTO view_as_rows VALUES (1)",
                "WITH rows_to_update AS (SELECT id FROM view_as_rows) "
                "UPDATE view_as_rows SET id = 2",
                "WITH rows AS (SELECT 1) SELECT * INTO OUTFILE '/tmp/view-as-cte-dump' FROM rows",
                "ALTER TABLE agency_state ADD COLUMN changed INT",
                "SELECT 1 INTO OUTFILE '/tmp/view-as-dump'",
                "SELECT GET_LOCK('view-as-lock', 0)",
                "SELECT NEXT VALUE FOR agency_sequence",
                "SELECT 1; UPDATE agency_state SET changed = 1",
                "SELECT '--x'; UPDATE agency_state SET changed = 1",
                "SELECT '#'; UPDATE agency_state SET changed = 1",
                "SELECT `x\\`; UPDATE agency_state SET changed = 1",
                "EXPLAIN ANALYZE UPDATE agency_state SET changed = 1",
                "USE cyaa00000000000000000000000000000000",
                "SET GLOBAL transaction_read_only = 0",
                "SET PASSWORD = 'synthetic-password'",
                "SET ROLE agency_writer",
                "START SLAVE",
                "KILL 99999",
            ):
                with self.subTest(statement=statement), self.assertRaises(ViewAsRefused):
                    _view_as_read_only_execute(execute, statement, None, False, None)
            _view_as_read_only_execute(execute, "SET NAMES utf8mb4", None, False, None)
            _view_as_read_only_execute(execute, "SELECT id FROM agency_state", None, False, None)
            _view_as_read_only_execute(execute, "SELECT '--x'", None, False, None)
            _view_as_read_only_execute(execute, "SELECT '#'", None, False, None)

        self.assertTrue(executed)
        self.assertEqual(
            [call.kwargs["reason_code"] for call in record_change.call_args_list],
            ["AGENCY_SESSION_CHANGE"] * 5
            + ["AGENCY_STATE_WRITE"] * 14
            + ["AGENCY_SESSION_CHANGE"] * 3
            + ["AGENCY_STATE_WRITE"] * 2,
        )

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_external_dns_target_is_refused_before_resolution(self, _atomic, record_change):
        from cya.view_as.effects import _guard_dns_target

        with bind(context()):
            with self.assertRaises(ViewAsRefused):
                _guard_dns_target("external.invalid")

        self.assertEqual(record_change.call_args.kwargs["reason_code"], "OUTBOUND_NETWORK")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_agency_command_write_is_refused_before_argument_validation(
        self, _atomic, record_change
    ):
        from cya.core.audit_commands import run_command

        with bind(context()):
            with self.assertRaises(ViewAsRefused):
                run_command(
                    organization_id=str(uuid.uuid4()),
                    operation_id=str(uuid.uuid4()),
                    command_type="SYNTHETIC",
                    request_digest="0" * 64,
                    correlation_id=str(uuid.uuid4()),
                    request_attempt_id=str(uuid.uuid4()),
                    authorize=lambda _organization: None,
                    prepare=lambda _actor: None,
                )

        self.assertEqual(record_change.call_args.kwargs["reason_code"], "AGENCY_STATE_WRITE")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_notification_smtp_queue_cache_readiness_and_live_updates_are_refused(
        self, _atomic, record_change
    ):
        from cya.accounts.ratelimit import LIMITER
        from cya.attention.shared_picture import LocalStore
        from cya.checklists import published_cache
        from cya.live_updates.publish import publish_vehicle_update
        from cya.notifications.enqueue import enqueue
        from cya.notifications.hooks import wake
        from cya.notifications.relay import SmtpTransport

        attempts = (
            (
                lambda: enqueue(
                    None,
                    source_event_type="synthetic",
                    source_event_id=str(uuid.uuid4()),
                    event_type="synthetic",
                    template_key="synthetic",
                    payload={},
                    deep_link="/",
                ),
                "NOTIFICATION_OUTBOX_WRITE",
            ),
            (lambda: SmtpTransport().send(None, None, [], "", ""), "SMTP_SEND"),
            (lambda: LIMITER.hit("route", 1, 60), "SIGN_IN_COUNTER_WRITE"),
            (lambda: wake("org"), "JOB_QUEUE_WRITE"),
            (
                lambda: publish_vehicle_update(
                    organization_id=str(uuid.uuid4()),
                    vehicle_id=str(uuid.uuid4()),
                    event_id=str(uuid.uuid4()),
                    kind="synthetic",
                ),
                "LIVE_UPDATE_PUBLISH",
            ),
            (lambda: published_cache.remember(None, []), "SHARED_CACHE_WRITE"),
            (lambda: LocalStore().put("org", 1, "{}"), "READINESS_PICTURE_WRITE"),
        )
        for attempt, reason in attempts:
            with self.subTest(reason=reason), bind(context()):
                with self.assertRaises(ViewAsRefused):
                    attempt()

        self.assertEqual(
            [call.kwargs["reason_code"] for call in record_change.call_args_list],
            [reason for _attempt, reason in attempts],
        )


class RequestOutcomeTests(SimpleTestCase):
    def test_only_a_server_failure_is_an_error(self):
        from cya.view_as.middleware import _outcome

        cases = {
            (200, False): "SHOWN",
            (404, False): "SHOWN",
            (400, False): "SHOWN",
            (302, False): "REDIRECTED",
            (403, False): "REFUSED",
            (200, True): "REFUSED",
            (500, False): "ERROR",
            (503, False): "ERROR",
        }
        for (status, denied), outcome in cases.items():
            with self.subTest(status=status, denied=denied):
                self.assertEqual(_outcome(status, denied), outcome)
