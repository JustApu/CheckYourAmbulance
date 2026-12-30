"""Authenticated vehicle update socket: identifier-only hints, and a session's pushed rows.

A page in an inspection session may name it (?session=<id>). If the user is a recorded
participant, the socket also joins that session's group and relays the item rows pushed
after a check (SPEC 8.3.0 §17.3, cya.attention.live_rows); otherwise the name is ignored,
so nothing reveals whether the session exists. Every other frame stays identifier-only.
"""

import asyncio
import json
import logging
import threading
import uuid
from urllib.parse import parse_qs

from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.utils import timezone

from cya.accounts.middleware import SESSION_AUTH_TIME_KEY
from cya.live_updates.auth import (
    session_participant,
    socket_access,
    socket_access_still_valid,
    socket_agency,
    view_as_access,
    view_as_participant,
)
from cya.live_updates.events import ASSET_EVENT_KINDS, EVENT_KINDS
from cya.live_updates.groups import asset_group, session_group, vehicle_group, view_as_group
from cya.view_as import live as view_as_live

logger = logging.getLogger(__name__)

_connection_lock = threading.Lock()
_connections_by_user = {}


def _canonical_uuid(value):
    try:
        return str(uuid.UUID(str(value))) == str(value)
    except (ValueError, TypeError, AttributeError):
        return False


def _reserve_connection(user_id):
    with _connection_lock:
        count = _connections_by_user.get(user_id, 0)
        if count >= settings.CYA_LIVE_MAX_CONNECTIONS_PER_USER:
            return False
        _connections_by_user[user_id] = count + 1
        return True


def _release_connection(user_id):
    with _connection_lock:
        count = _connections_by_user.get(user_id, 0)
        if count <= 1:
            _connections_by_user.pop(user_id, None)
        else:
            _connections_by_user[user_id] = count - 1


class VehicleLiveConsumer(AsyncWebsocketConsumer):
    """Only current agency members with the right module permission may join a subject group."""

    subject_kind = "vehicle"
    subject_key = "vehicle_id"
    group_for = staticmethod(vehicle_group)
    frame_type = "vehicle.update"
    event_kinds = EVENT_KINDS
    supports_sessions = True

    async def connect(self):
        self.subject_id = str(self.scope["url_route"]["kwargs"][self.subject_key])
        if self.supports_sessions:
            self.vehicle_id = self.subject_id
        self.view_as = self.scope.get("cya_view_as_context")
        if self.view_as is not None:
            await self._connect_view_as()
            return
        session = self.scope.get("session")
        if session is None:
            await self.close(code=4401)
            return
        try:
            self.agency = await socket_agency(session)
            access = (
                None
                if self.agency is None
                else await socket_access(
                    self.agency, session, self.subject_id, subject_kind=self.subject_kind
                )
            )
        except Exception as error:
            logger.error("live connection authorization unavailable (%s)", type(error).__name__)
            await self.close(code=1011)
            return
        if access is None:
            await self.close(code=4401)
            return
        self.user_id, self.organization_id = access
        self.auth_time = session.get(SESSION_AUTH_TIME_KEY)
        self.group_name = self.group_for(
            self.agency.agency_id, self.organization_id, self.subject_id
        )
        self.reserved = False
        self.subscribed = []
        self.auth_task = None
        self.session_id = None
        self.session_group = None
        if self.supports_sessions:
            requested = parse_qs(self.scope.get("query_string", b"").decode("latin-1")).get(
                "session"
            )
            if requested and len(requested) == 1 and _canonical_uuid(requested[0]):
                self.session_id = requested[0]

        if not _reserve_connection(self.user_id):
            await self.close(code=4429)
            return
        self.reserved = True
        try:
            await self._subscribe(self.group_name)
            if self.session_id is not None and await session_participant(
                self.agency, self.user_id, self.organization_id, self.vehicle_id, self.session_id
            ):
                self.session_group = session_group(
                    self.agency.agency_id, self.organization_id, self.session_id
                )
                await self._subscribe(self.session_group)
            await self.accept()
            await self._send_json(self._ready_message())
            self.auth_task = asyncio.create_task(self._reauthorize_periodically())
        except Exception as error:
            logger.error("live connection setup failed (%s)", type(error).__name__)
            await self.close(code=1011)
            await self._cleanup()

    async def _connect_view_as(self):
        """A socket bound to a view-as access (TEN-15): the target's own groups, read-only."""
        context = self.view_as
        self.reserved = False
        self.subscribed = []
        self.auth_task = self.expiry_task = None
        self.session_id = self.session_group = None
        self.access_group = view_as_group(context.access_id)
        try:
            access = await view_as_access(context, self.subject_id, subject_kind=self.subject_kind)
        except Exception as error:
            logger.error("live connection authorization unavailable (%s)", type(error).__name__)
            await self.close(code=1011)
            return
        if access is None:
            await self.close(code=4403)
            return
        self.user_id, self.organization_id = access
        self.agency_id = context.agency_id
        self.group_name = self.group_for(self.agency_id, self.organization_id, self.subject_id)
        if self.supports_sessions:
            requested = parse_qs(self.scope.get("query_string", b"").decode("latin-1")).get(
                "session"
            )
            if requested and len(requested) == 1 and _canonical_uuid(requested[0]):
                self.session_id = requested[0]
        # Counted against the administrator, never the target user.
        self.reserve_key = f"view-as:{context.administrator_id}"
        if not _reserve_connection(self.reserve_key):
            await self.close(code=4429)
            return
        self.reserved = True
        try:
            await self._subscribe(self.access_group)
            await self._subscribe(self.group_name)
            if self.session_id is not None and await view_as_participant(
                context, self.organization_id, self.vehicle_id, self.session_id
            ):
                self.session_group = session_group(
                    self.agency_id, self.organization_id, self.session_id
                )
                await self._subscribe(self.session_group)
            await self.accept()
            await self._send_json(self._ready_message())
            self.auth_task = asyncio.create_task(self._reauthorize_periodically())
            self.expiry_task = asyncio.create_task(self._close_at_expiry())
        except Exception as error:
            logger.error("live connection setup failed (%s)", type(error).__name__)
            await self.close(code=1011)
            await self._cleanup()

    def _ready_message(self):
        return {"type": "connection.ready", f"{self.subject_kind}_id": self.subject_id}

    async def _subscribe(self, group):
        """Join a group, and record it at once so cleanup leaves it even if setup fails later."""
        await view_as_live.subscribe(self.scope, self.channel_layer, group, self.channel_name)
        self.subscribed.append(group)

    async def _close_at_expiry(self):
        """An expired access closes its connections at its end instant (TEN-15)."""
        from django.utils import timezone

        expires_at = self.scope.get("cya_view_as_expires_at")
        if expires_at is None:
            return
        await asyncio.sleep(max(0.0, (expires_at - timezone.now()).total_seconds()))
        await self.close(code=4403)

    async def _view_as_still_valid(self, timeout=None):
        """Recheck the access, administrator, target, agency and group; close if any fails.

        With a timeout, a check that has not finished in time counts as one that cannot be
        made, so the connection closes at that deadline (TEN-15).
        """
        try:
            access = await asyncio.wait_for(
                view_as_access(self.view_as, self.subject_id, subject_kind=self.subject_kind),
                timeout=timeout,
            )
        except Exception as error:
            logger.error("view-as recheck unavailable (%s)", type(error).__name__)
            await self.close(code=1011)
            return False
        if access != (self.user_id, self.organization_id):
            await self.close(code=4403)
            return False
        # The cut-off is this check (SPEC 12.2.1): its last step, with nothing awaited between it
        # and the send that follows, confirms the access has not reached its end instant.
        expires_at = self.scope.get("cya_view_as_expires_at")
        if expires_at is not None and timezone.now() >= expires_at:
            await self.close(code=4403)
            return False
        return True

    async def view_as_close(self, _event):
        """The access ended: close now, whatever else is pending."""
        task = getattr(self, "send_task", None)
        if task is not None:
            task.cancel()  # a pending send never goes out after the close
            self.send_task = None
        await self.close(code=4403)

    async def view_as_recheck(self, _event):
        if getattr(self, "view_as", None) is not None:
            # Off the handler, like a pre-send check, so a delivered view_as.close is never held
            # behind a stalled recheck (#433 Codex finding on view_as_recheck).
            self._queue_view_as_send(None)

    async def disconnect(self, close_code):
        await self._cleanup()

    async def _cleanup(self):
        for name in ("auth_task", "expiry_task", "send_task"):
            task = getattr(self, name, None)
            if task is not None and task is not asyncio.current_task():
                task.cancel()
                setattr(self, name, None)
        # Leave every group joined so far, the newest first, also after a partial setup (#433
        # Codex finding 7451199367); a failure to leave one group does not skip the others.
        subscribed, self.subscribed = getattr(self, "subscribed", None) or [], []
        for group in reversed(subscribed):
            try:
                await view_as_live.unsubscribe(
                    self.scope, self.channel_layer, group, self.channel_name
                )
            except Exception as error:
                logger.error("live group cleanup failed (%s)", type(error).__name__)
        if getattr(self, "reserved", False):
            _release_connection(getattr(self, "reserve_key", None) or self.user_id)
            self.reserved = False

    async def _reauthorize_periodically(self):
        loop = asyncio.get_running_loop()
        next_check = loop.time()
        while True:
            if getattr(self, "view_as", None) is not None:
                # Channels may drop a group message silently (a recipient over capacity), so a
                # view-as connection does not rely on the close message alone. TEN-15 bounds the
                # close at CYA_VIEW_AS_LIVE_RECHECK_SECONDS when that message is lost: a check
                # starts every half of it on a fixed schedule and must finish within the other
                # half, or the connection closes. A change just after one check starts is seen
                # by the next, which starts within half the bound and ends within the bound.
                half = settings.CYA_VIEW_AS_LIVE_RECHECK_SECONDS / 2
                next_check += half
                await asyncio.sleep(max(0.0, next_check - loop.time()))
                if not await self._view_as_still_valid(timeout=half):
                    return
                continue
            await asyncio.sleep(settings.CYA_LIVE_AUTH_RECHECK_SECONDS)
            try:
                valid = await socket_access_still_valid(
                    self.agency,
                    self.user_id,
                    self.organization_id,
                    self.subject_id,
                    self.auth_time,
                    subject_kind=self.subject_kind,
                )
            except Exception as error:
                logger.error(
                    "live connection reauthorization unavailable (%s)", type(error).__name__
                )
                await self.close(code=1011)
                return
            if not valid:
                await self.close(code=4403)
                return

    async def receive(self, text_data=None, bytes_data=None):
        if getattr(self, "view_as", None) is not None:
            # TEN-15: a client message is refused and recorded as a denied action of the
            # administrator (#433). The view-as watcher writes the VIEW_AS_DENIED record, then
            # closes the connection (4403, or 1011 if the record cannot be written).
            from cya.view_as.context import ViewAsAuditUnavailable, ViewAsRefused, refuse

            try:
                refuse("CLIENT_MESSAGE")
            except ViewAsRefused:
                return
            except ViewAsAuditUnavailable:
                await self.close(code=1011)
                return
            await self.close(code=4403)  # not bound to a frame: refuse without a record
            return
        if (
            text_data is not None
            and len(text_data.encode("utf-8")) > settings.CYA_LIVE_MAX_MESSAGE_BYTES
        ):
            await self.close(code=1009)
        elif bytes_data is not None and len(bytes_data) > settings.CYA_LIVE_MAX_MESSAGE_BYTES:
            await self.close(code=1009)
        else:
            # This protocol is server-to-client only. Client frames cannot change state.
            await self.close(code=4400)

    async def live_update(self, event):
        subject_key = getattr(self, "subject_key", "vehicle_id")
        subject_id = event.get(subject_key)
        event_id = event.get("event_id")
        kind = event.get("kind")
        item_id = event.get("item_id")
        if (
            event.get("organization_id") != self.organization_id
            or subject_id != self.subject_id
            or not _canonical_uuid(event_id)
            or not isinstance(kind, str)
            or kind not in getattr(self, "event_kinds", EVENT_KINDS)
            or (item_id is not None and not _canonical_uuid(item_id))
        ):
            logger.error("invalid live update rejected")
            return
        frame = {
            "type": getattr(self, "frame_type", "vehicle.update"),
            "event_id": event_id,
            "kind": kind,
        }
        if item_id is not None:
            frame["item_id"] = item_id  # issue #278: only this item's rows can have changed
        if getattr(self, "view_as", None) is not None:
            self._queue_view_as_send(frame)  # TEN-15: checked before each update is sent
            return
        await self._send_json(frame)

    async def live_rows(self, event):
        """A session's pushed item rows (SPEC 8.3.0), relayed only on a socket that joined it."""
        items = event.get("items")
        if (
            self.session_group is None
            or event.get("organization_id") != self.organization_id
            or event.get("vehicle_id") != self.vehicle_id
            or event.get("session_id") != self.session_id
            or not _canonical_uuid(event.get("event_id"))
            or not _canonical_uuid(event.get("item_id"))
            or not isinstance(event.get("as_of"), str)
            or not isinstance(items, list)
            or not all(
                isinstance(item, dict) and item.get("item_id") == event["item_id"] for item in items
            )
        ):
            logger.error("invalid pushed rows rejected")
            return
        frame = {
            "type": "checklist.rows",
            "event_id": event["event_id"],
            "session_id": self.session_id,
            "item_id": event["item_id"],
            "as_of": event["as_of"],
            "items": items,
        }
        if getattr(self, "view_as", None) is not None:
            self._queue_view_as_send(frame)  # TEN-15: checked before each update is sent
            return
        await self._send_json(frame)

    def _queue_view_as_send(self, frame):
        """Check the access, then send the frame if any, in a task of its own (TEN-15, #433).

        Channels runs one handler at a time, so a pre-send check awaited in the handler would
        hold a delivered view_as.close behind it. Here the handler returns at once and the close
        runs when it arrives, cancelling every check and send still pending. Updates keep their order: each
        send waits for the one before it. The check is bounded like the periodic one.
        """
        previous = getattr(self, "send_task", None)
        timeout = settings.CYA_VIEW_AS_LIVE_RECHECK_SECONDS / 2

        async def checked_send():
            if previous is not None:
                try:
                    await previous  # cancelling this send cancels the ones before it too
                except Exception:
                    pass  # its outcome is its own; only the order matters here
            if await self._view_as_still_valid(timeout=timeout) and frame is not None:
                await self._send_json(frame)

        self.send_task = asyncio.create_task(checked_send())

    async def _send_json(self, value):
        await self.send(text_data=json.dumps(value, ensure_ascii=True, separators=(",", ":")))


class AssetLiveConsumer(VehicleLiveConsumer):
    """Equipment check hints use an asset-scoped group and authorizer, never vehicle rows."""

    subject_kind = "asset"
    subject_key = "asset_id"
    group_for = staticmethod(asset_group)
    frame_type = "asset.update"
    event_kinds = ASSET_EVENT_KINDS
    supports_sessions = False
