import asyncio
import socket
import tempfile
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import mock

from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse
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

    def test_context_preserves_administrator_and_target_as_distinct_identities(self):
        from cya.routing.models import TroubleshootAccess

        values = [str(uuid.uuid4()) for _ in range(4)]
        access = SimpleNamespace(
            pk=values[0],
            administrator_id=values[1],
            scope_ids=[values[2]],
            agency_id=values[3],
            scope_kind=TroubleshootAccess.VIEW_AS,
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
        response = ViewAsMiddleware(lambda current_request: current_request.session.flush())(request)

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
    def test_read_only_write_remains_denied_if_the_view_catches_it(
        self, _atomic, record_change
    ):
        from cya.routing.context import _view_as_read_only_execute

        request = self.request()

        def application(_request):
            def fail_write(*_args):
                raise DatabaseError(1792, "read only")

            try:
                _view_as_read_only_execute(
                    fail_write, "UPDATE", None, False, None
                )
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
                {"type": "websocket", "cya_view_as_context": context()},
                lambda: None,
                send,
            )

        asyncio.run(run())

        self.assertEqual(sent, [{"type": "websocket.close", "code": 4403}])
        self.assertTrue(called)
        self.assertIsNone(current())
        self.assertEqual(record_change.call_args.kwargs["reason_code"], "CHANNEL_LAYER_WRITE")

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
        self.assertEqual(
            record_change.call_args.kwargs["reason_code"], "AGENCY_SELECTION_MISMATCH"
        )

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
    def test_external_dns_lookup_is_refused(self, _atomic, record_change):
        with bind(context()):
            with self.assertRaises(ViewAsRefused):
                socket.getaddrinfo("external.invalid", 443)

        self.assertEqual(record_change.call_args.kwargs["reason_code"], "OUTBOUND_NETWORK")

    @mock.patch("cya.routing.audit.record_change")
    @mock.patch("django.db.transaction.atomic", return_value=nullcontext())
    def test_agency_command_write_is_refused_before_argument_validation(
        self, _atomic, record_change
    ):
        from cya.core.audit_commands import run_command

        with bind(context()):
            with self.assertRaises(ViewAsRefused):
                run_command()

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
            (lambda: enqueue(None), "NOTIFICATION_OUTBOX_WRITE"),
            (lambda: SmtpTransport().send(), "SMTP_SEND"),
            (lambda: LIMITER.hit("route", 1, 60), "SIGN_IN_COUNTER_WRITE"),
            (lambda: wake("org"), "JOB_QUEUE_WRITE"),
            (lambda: publish_vehicle_update(), "LIVE_UPDATE_PUBLISH"),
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
