"""View-as WebSockets: bound to the access, checked before each send, closed at once (TEN-15, #417).

Each test opens the administrator's own socket through the production ASGI stack (session, the
view-as resolver, the view-as boundary, the router) and then makes one transition with no update
pending. The connection must close by itself.
"""

import asyncio
import io
import uuid
from datetime import timedelta
from unittest import mock

from asgiref.sync import sync_to_async
from asgiref.testing import ApplicationCommunicator
from channels.layers import get_channel_layer
from channels.routing import URLRouter
from channels.sessions import SessionMiddlewareStack
from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.authorization import commands
from cya.authorization.policy import Role
from cya.checklists.models import Vehicle
from cya.live_updates import auth as live_auth
from cya.live_updates import consumer as consumer_module
from cya.live_updates.groups import session_group, vehicle_group
from cya.live_updates.routing import websocket_urlpatterns
from cya.routing import admin_lifecycle, troubleshoot, troubleshoot_read
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency, RoutingAuditEvent
from cya.routing.test_troubleshoot_scope import make_admin
from cya.routing.test_troubleshoot_view_as import ViewAsCase, grant_crew
from cya.testing.agency import TEST_AGENCY_ID
from cya.view_as import closing
from cya.view_as.context import bind, from_access, route_name
from cya.view_as.middleware import ViewAsASGIMiddleware
from cya.view_as.resolver import ViewAsASGIResolver

CLOSED = {"type": "websocket.close", "code": 4403}


def _application():
    return SessionMiddlewareStack(
        ViewAsASGIResolver(ViewAsASGIMiddleware(URLRouter(websocket_urlpatterns)))
    )


class ViewAsLiveTests(ViewAsCase):
    def setUp(self):
        super().setUp()
        self.vehicle = self.vehicles[0]
        grant_crew(self.users[1])  # the bootstrap promotes an active Crew member
        call_command(
            "bootstrap_administrator",
            organization=self.org.pk,
            user=self.users[1].pk,
            stdout=io.StringIO(),
        )
        self.agency_admin = self.users[1]

    def communicator(self, query=b""):
        cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        return ApplicationCommunicator(
            _application(),
            {
                "type": "websocket",
                "path": f"/ws/v1/vehicles/{self.vehicle.pk}/live/",
                "headers": [
                    (b"host", b"testserver"),
                    (b"cookie", f"{settings.SESSION_COOKIE_NAME}={cookie}".encode()),
                ],
                "query_string": query,
                "subprotocols": [],
            },
        )

    def run_socket(self, transition, *, expect=CLOSED, wait=5):
        """Connect as the administrator, make one transition, return what the socket did next."""

        async def scenario():
            socket = self.communicator()
            await socket.send_input({"type": "websocket.connect"})
            accepted = await socket.receive_output(timeout=5)
            self.assertEqual(accepted["type"], "websocket.accept")
            ready = await socket.receive_output(timeout=5)
            self.assertIn('"type":"connection.ready"', ready["text"])
            if transition is not None:
                await transition()
            after = await socket.receive_output(timeout=wait)
            await socket.send_input({"type": "websocket.disconnect", "code": 1000})
            await socket.wait(timeout=5)
            return after

        after = asyncio.run(scenario())
        self.assertEqual(after, expect)

    def command_context(self):
        return {
            "organization_id": str(self.org.pk),
            "actor_id": str(self.agency_admin.pk),
            "target_id": str(self.users[0].pk),
            "operation_id": str(uuid.uuid4()),
            "correlation_id": str(uuid.uuid4()),
            "request_attempt_id": str(uuid.uuid4()),
        }

    def test_without_an_open_access_the_socket_is_not_view_as(self):
        async def scenario():
            socket = self.communicator()
            await socket.send_input({"type": "websocket.connect"})
            return await socket.receive_output(timeout=5)

        # The administrator's session names no agency user: not a member, so refused.
        self.assertEqual(asyncio.run(scenario())["type"], "websocket.close")

    def test_the_socket_audit_frame_carries_the_route_name_only(self):
        # #417: audits name the WebSocket route, never its path or query string.
        self.open_view_as()
        seen = {}

        async def capture(scope, _receive, send):
            seen.update(scope)
            await send({"type": "websocket.close", "code": 1000})

        async def scenario():
            cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].value
            socket = ApplicationCommunicator(
                SessionMiddlewareStack(ViewAsASGIResolver(capture)),
                {
                    "type": "websocket",
                    "path": f"/ws/v1/vehicles/{self.vehicle.pk}/live/",
                    "headers": [
                        (b"host", b"testserver"),
                        (b"cookie", f"{settings.SESSION_COOKIE_NAME}={cookie}".encode()),
                    ],
                    "query_string": f"session={uuid.uuid4()}".encode(),
                    "subprotocols": [],
                },
            )
            await socket.send_input({"type": "websocket.connect"})
            return await socket.receive_output(timeout=5)

        asyncio.run(scenario())
        self.assertEqual(seen["cya_view_as_route_name"], "vehicle-live-updates")
        self.assertNotIn("url_route", seen)  # bound before the router adds it
        with bind(seen["cya_view_as_context"], scope=seen) as frame:
            self.assertEqual(route_name(frame), "vehicle-live-updates")

    def test_an_access_ended_during_the_check_fails_that_check(self):
        # SPEC 12.2.1: a check that is still running when the access ends must not pass.
        access = self.open_view_as()
        context = from_access(access, str(self.admin.pk))
        real = live_auth._current_access

        def ending_meanwhile(*args, **kwargs):
            troubleshoot.end_access(str(access.pk), administrator_id=str(self.admin.pk))
            return real(*args, **kwargs)

        self.assertIsNotNone(live_auth._view_as_access(context, str(self.vehicle.pk)))
        with mock.patch.object(live_auth, "_current_access", ending_meanwhile):
            self.assertIsNone(live_auth._view_as_access(context, str(self.vehicle.pk)))

    def test_an_access_ended_inside_the_routing_check_fails_that_check(self):
        # The last step re-reads the access, so an end during check_view_as's own steps fails too.
        access = self.open_view_as()
        context = from_access(access, str(self.admin.pk))
        real = troubleshoot_read.view_as_target_qualifies

        def ending_meanwhile(*args, **kwargs):
            troubleshoot.end_access(str(access.pk), administrator_id=str(self.admin.pk))
            return real(*args, **kwargs)

        with mock.patch.object(troubleshoot_read, "view_as_target_qualifies", ending_meanwhile):
            self.assertIsNone(live_auth._view_as_access(context, str(self.vehicle.pk)))

    def test_a_vehicle_the_target_cannot_read_is_refused(self):
        # TEN-15: a bound connection joins only groups the target's own connection could join.
        self.open_view_as()
        other = Organization.objects.create(name="Synthetic other organization", station_zone="UTC")
        self.vehicle = Vehicle.objects.create(
            organization=other, display_name="Synthetic hidden vehicle", number="H1"
        )

        async def scenario():
            socket = self.communicator()
            await socket.send_input({"type": "websocket.connect"})
            return await socket.receive_output(timeout=5)

        self.assertEqual(asyncio.run(scenario())["type"], "websocket.close")

    def test_a_session_the_target_has_not_joined_is_not_joined(self):
        self.open_view_as()
        session_id = str(uuid.uuid4())
        org_id, vehicle_id = str(self.org.pk), str(self.vehicle.pk)

        def update():
            return {
                "type": "live.update",
                "organization_id": org_id,
                "vehicle_id": vehicle_id,
                "event_id": str(uuid.uuid4()),
                "kind": "check.recorded",
            }

        async def scenario():
            socket = self.communicator(query=f"session={session_id}".encode())
            await socket.send_input({"type": "websocket.connect"})
            self.assertEqual((await socket.receive_output(timeout=5))["type"], "websocket.accept")
            await socket.receive_output(timeout=5)  # connection.ready
            layer = get_channel_layer()
            await layer.group_send(session_group(TEST_AGENCY_ID, org_id, session_id), update())
            nothing = await socket.receive_nothing(timeout=0.5)
            # Control: the same update on the vehicle group the target may join does arrive.
            await layer.group_send(vehicle_group(TEST_AGENCY_ID, org_id, vehicle_id), update())
            delivered = await socket.receive_output(timeout=5)
            await socket.send_input({"type": "websocket.disconnect", "code": 1000})
            await socket.wait(timeout=5)
            return nothing, delivered

        nothing, delivered = asyncio.run(scenario())
        self.assertTrue(nothing)
        self.assertEqual(delivered["type"], "websocket.send")

    def test_ending_the_access_closes_the_socket(self):
        access = self.open_view_as()
        end = sync_to_async(troubleshoot.end_access)
        self.run_socket(lambda: end(str(access.pk), administrator_id=str(self.admin.pk)))

    def test_signing_out_closes_the_socket(self):
        self.open_view_as()
        self.run_socket(lambda: sync_to_async(troubleshoot.end_at_sign_out)(str(self.admin.pk)))

    def test_deactivating_the_administrator_closes_the_socket(self):
        self.open_view_as()

        other = make_admin()
        deactivate = sync_to_async(admin_lifecycle.deactivate_system_administrator)
        self.run_socket(
            lambda: deactivate(
                str(self.admin.pk), actor_id=str(other.pk), operation_id=str(uuid.uuid4())
            )
        )

    def test_deactivating_the_target_closes_the_socket(self):
        self.open_view_as()
        deactivate = sync_to_async(commands.set_user_active)
        self.run_socket(lambda: deactivate(active=False, **self.command_context()))

    def test_the_target_losing_every_role_closes_the_socket(self):
        self.open_view_as()
        revoke = sync_to_async(commands.change_role)
        self.run_socket(lambda: revoke(role=Role.CREW, action="REVOKE", **self.command_context()))

    def test_the_agency_leaving_the_active_state_closes_the_socket(self):
        self.open_view_as()

        def suspend():
            with transaction.atomic(using=ROUTING_ALIAS):
                Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(
                    state=Agency.SUSPENDED
                )
                closing.recheck_agency(TEST_AGENCY_ID)

        self.run_socket(sync_to_async(suspend))

    def test_an_expired_access_closes_at_its_end_instant(self):
        # Opened so that it expires two seconds from now; nothing else happens.
        self.open_view_as(now=timezone.now() - timedelta(hours=4) + timedelta(seconds=2))
        self.run_socket(None, wait=8)

    def assert_no_update_after(self, transition, *, before_update=0.0):
        """With the close message lost, an update enqueued after the transition is never sent."""
        org_id, vehicle_id = str(self.org.pk), str(self.vehicle.pk)

        async def scenario():
            socket = self.communicator()
            await socket.send_input({"type": "websocket.connect"})
            self.assertEqual((await socket.receive_output(timeout=5))["type"], "websocket.accept")
            await socket.receive_output(timeout=5)  # connection.ready
            await transition()
            await asyncio.sleep(before_update)
            await get_channel_layer().group_send(
                vehicle_group(TEST_AGENCY_ID, org_id, vehicle_id),
                {
                    "type": "live.update",
                    "organization_id": org_id,
                    "vehicle_id": vehicle_id,
                    "event_id": str(uuid.uuid4()),
                    "kind": "check.recorded",
                },
            )
            outputs = []
            while True:
                output = await socket.receive_output(timeout=5)
                outputs.append(output)
                if output["type"] == "websocket.close":
                    break
            await socket.send_input({"type": "websocket.disconnect", "code": 1000})
            await socket.wait(timeout=5)
            return outputs

        with mock.patch("cya.view_as.closing._send"):
            outputs = asyncio.run(scenario())
        self.assertEqual([o["type"] for o in outputs][-1], "websocket.close")
        self.assertNotIn("websocket.send", [o["type"] for o in outputs])

    def test_no_update_is_sent_after_the_access_is_ended(self):
        access = self.open_view_as()
        end = sync_to_async(troubleshoot.end_access)
        self.assert_no_update_after(
            lambda: end(str(access.pk), administrator_id=str(self.admin.pk))
        )

    def test_no_update_is_sent_after_the_access_expires(self):
        self.open_view_as(now=timezone.now() - timedelta(hours=4) + timedelta(seconds=1))

        async def wait_past_the_end():
            await asyncio.sleep(1.2)

        self.assert_no_update_after(wait_past_the_end)

    def test_no_update_is_sent_after_the_administrator_signs_out(self):
        self.open_view_as()
        self.assert_no_update_after(
            lambda: sync_to_async(troubleshoot.end_at_sign_out)(str(self.admin.pk))
        )

    def test_no_update_is_sent_after_the_administrator_is_deactivated(self):
        self.open_view_as()
        other = make_admin()
        deactivate = sync_to_async(admin_lifecycle.deactivate_system_administrator)
        self.assert_no_update_after(
            lambda: deactivate(
                str(self.admin.pk), actor_id=str(other.pk), operation_id=str(uuid.uuid4())
            )
        )

    def test_no_update_is_sent_after_the_target_loses_every_role(self):
        self.open_view_as()
        revoke = sync_to_async(commands.change_role)
        self.assert_no_update_after(
            lambda: revoke(role=Role.CREW, action="REVOKE", **self.command_context())
        )

    def test_no_update_is_sent_after_the_agency_is_suspended(self):
        self.open_view_as()

        def suspend():
            with transaction.atomic(using=ROUTING_ALIAS):
                Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(
                    state=Agency.SUSPENDED
                )

        self.assert_no_update_after(sync_to_async(suspend))

    def test_an_update_is_not_sent_once_the_target_stops_qualifying(self):
        access = self.open_view_as()

        async def stale_update():
            # No hook runs: the account changes underneath, then an update arrives.
            await sync_to_async(
                lambda: User.objects.filter(pk=self.users[0].pk).update(active=False)
            )()
            await get_channel_layer().group_send(
                vehicle_group(TEST_AGENCY_ID, str(self.org.pk), str(self.vehicle.pk)),
                {
                    "type": "live.update",
                    "organization_id": str(self.org.pk),
                    "vehicle_id": str(self.vehicle.pk),
                    "event_id": str(uuid.uuid4()),
                    "kind": "check.recorded",
                },
            )

        self.run_socket(stale_update)
        # The access ends too, not only the socket (#433 7449982931): left open, it would keep
        # this administrator from opening another view-as access until it expired.
        self.assertEqual(self.end_of(access).how, "TARGET_INELIGIBLE")

    @override_settings(CYA_VIEW_AS_LIVE_RECHECK_SECONDS=1)
    def test_a_lost_close_message_still_closes_within_the_recheck_interval(self):
        # Channels may drop a group message silently; simulate every message being lost.
        # TEN-15 (SPEC 12.2.0): with the message lost, the socket still closes within 2 seconds.
        access = self.open_view_as()
        end = sync_to_async(troubleshoot.end_access)
        with mock.patch("cya.view_as.closing._send"):
            self.run_socket(
                lambda: end(str(access.pk), administrator_id=str(self.admin.pk)), wait=2
            )

    @override_settings(CYA_VIEW_AS_LIVE_RECHECK_SECONDS=1)
    def test_a_stalled_check_with_the_close_message_lost_still_closes_within_the_bound(self):
        # TEN-15 (SPEC 12.2.0): the bound holds end to end, even when the check itself stalls.
        access = self.open_view_as()
        real = consumer_module.view_as_access
        calls = []

        async def stalling(*args, **kwargs):
            calls.append(None)
            if len(calls) == 1:
                return await real(*args, **kwargs)
            await asyncio.sleep(30)

        end = sync_to_async(troubleshoot.end_access)
        with (
            mock.patch("cya.view_as.closing._send"),
            mock.patch.object(consumer_module, "view_as_access", stalling),
        ):
            self.run_socket(
                lambda: end(str(access.pk), administrator_id=str(self.admin.pk)),
                expect={"type": "websocket.close", "code": 1011},
                wait=2,
            )

    def test_a_delivered_close_is_not_held_behind_a_stalled_update_check(self):
        # TEN-15 (SPEC 12.2.0, #433 7449920628): an update's pre-send check stalls; the close
        # message, delivered, still closes the socket at once, before any check's deadline.
        access = self.open_view_as()
        real = consumer_module.view_as_access
        calls = []

        async def stalling(*args, **kwargs):
            calls.append(None)
            if len(calls) == 1:
                return await real(*args, **kwargs)
            await asyncio.sleep(30)

        end = sync_to_async(troubleshoot.end_access)

        async def update_then_end():
            await get_channel_layer().group_send(
                vehicle_group(TEST_AGENCY_ID, str(self.org.pk), str(self.vehicle.pk)),
                {
                    "type": "live.update",
                    "organization_id": str(self.org.pk),
                    "vehicle_id": str(self.vehicle.pk),
                    "event_id": str(uuid.uuid4()),
                    "kind": "check.recorded",
                },
            )
            await asyncio.sleep(0.1)  # the update's check is now in flight, and stalled
            await end(str(access.pk), administrator_id=str(self.admin.pk))

        with mock.patch.object(consumer_module, "view_as_access", stalling):
            # A stalled check closes with 1011 at its deadline (1 s after the update); the close
            # message closes with 4403 well before it.
            self.run_socket(update_then_end, wait=0.8)
        self.assertGreaterEqual(len(calls), 2)  # the update's check did start, and stalled

    def test_a_delivered_close_is_not_held_behind_a_stalled_recheck(self):
        # TEN-15 (SPEC 12.2.0, #433): a target change's recheck stalls; the close message,
        # delivered, still closes the socket at once, before any check's deadline.
        access = self.open_view_as()
        real = consumer_module.view_as_access
        calls = []

        async def stalling(*args, **kwargs):
            calls.append(None)
            if len(calls) == 1:
                return await real(*args, **kwargs)
            await asyncio.sleep(30)

        role_change = sync_to_async(commands.change_role)
        end = sync_to_async(troubleshoot.end_access)

        async def recheck_then_end():
            # A role grant keeps the target qualifying; its commit sends view_as.recheck.
            await role_change(role=Role.SUPERVISOR, action="GRANT", **self.command_context())
            await asyncio.sleep(0.1)  # the recheck is now in flight, and stalled
            await end(str(access.pk), administrator_id=str(self.admin.pk))

        with mock.patch.object(consumer_module, "view_as_access", stalling):
            self.run_socket(recheck_then_end, wait=0.8)
        self.assertGreaterEqual(len(calls), 2)  # the recheck did start, and stalled

    def test_a_partial_subscription_failure_leaves_the_groups_already_joined(self):
        # #433 (Codex 7451199367): the access group is joined, then the vehicle group fails;
        # the connection closes 1011 and the access group is left, not kept until expiry.
        self.open_view_as()
        real_subscribe = consumer_module.view_as_live.subscribe
        real_unsubscribe = consumer_module.view_as_live.unsubscribe
        joined, left = [], []

        async def subscribe(scope, layer, group, channel):
            if joined:
                raise RuntimeError("synthetic group_add failure")
            await real_subscribe(scope, layer, group, channel)
            joined.append(group)

        async def unsubscribe(scope, layer, group, channel):
            left.append(group)
            await real_unsubscribe(scope, layer, group, channel)

        async def scenario():
            socket = self.communicator()
            await socket.send_input({"type": "websocket.connect"})
            closed = await socket.receive_output(timeout=5)
            await socket.wait(timeout=5)
            return closed

        with (
            mock.patch.object(consumer_module.view_as_live, "subscribe", subscribe),
            mock.patch.object(consumer_module.view_as_live, "unsubscribe", unsubscribe),
            self.assertLogs("cya.live_updates.consumer", "ERROR"),
        ):
            closed = asyncio.run(scenario())
        self.assertEqual(closed, {"type": "websocket.close", "code": 1011})
        self.assertEqual(len(joined), 1)  # the access group, before the vehicle group failed
        self.assertEqual(left, joined)

    def test_a_client_message_is_refused_and_recorded(self):
        # TEN-15: any message the client sends is refused, and recorded as a denied action of
        # the administrator with the access id, the route name and a refusal code (#433).
        access = self.open_view_as()

        async def scenario():
            socket = self.communicator()
            await socket.send_input({"type": "websocket.connect"})
            self.assertEqual((await socket.receive_output(timeout=5))["type"], "websocket.accept")
            await socket.receive_output(timeout=5)  # connection.ready
            await socket.send_input({"type": "websocket.receive", "text": '{"type":"ping"}'})
            closed = await socket.receive_output(timeout=5)
            await socket.wait(timeout=5)
            return closed

        self.assertEqual(asyncio.run(scenario()), CLOSED)
        (event,) = RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(
            action="VIEW_AS_DENIED", target_id=access.pk
        )
        self.assertEqual(event.reason_code, "CLIENT_MESSAGE")
        self.assertEqual(event.new_snapshot["route_name"], "vehicle-live-updates")
        self.assertEqual(event.new_snapshot["method"], "WEBSOCKET")
        self.assertEqual(str(event.agency_id), str(TEST_AGENCY_ID))

    @override_settings(CYA_VIEW_AS_LIVE_RECHECK_SECONDS=1)
    def test_a_lost_recheck_message_still_closes_within_the_recheck_interval(self):
        self.open_view_as()
        deactivate = sync_to_async(commands.set_user_active)
        with mock.patch("cya.view_as.closing._send"):
            self.run_socket(lambda: deactivate(active=False, **self.command_context()), wait=2)
