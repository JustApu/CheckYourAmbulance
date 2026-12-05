import asyncio
import socket
import tempfile
import uuid
from contextlib import nullcontext
from unittest import mock

from django.http import HttpRequest, HttpResponse
from django.test import SimpleTestCase

from cya.view_as.context import ViewAsContext, ViewAsRefused, bind, current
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
        self.assertFalse(called)
        self.assertIsNone(current())
        self.assertEqual(
            record_change.call_args.kwargs["reason_code"], "WEBSOCKET_CHANNEL_WRITE"
        )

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
