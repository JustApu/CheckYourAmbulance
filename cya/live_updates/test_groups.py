"""Group names and process caches are scoped to the agency (TEN-3, issue #363)."""

import re
import uuid
from unittest import mock

from asgiref.sync import async_to_sync
from channels.layers import InMemoryChannelLayer
from django.db import transaction
from django.test import SimpleTestCase, TestCase

from cya.checklists import published_cache
from cya.live_updates.groups import asset_group, session_group, vehicle_group
from cya.routing.context import Selection, selected
from cya.testing.agency import TEST_AGENCY_ID

OTHER = "00000000-0000-4000-8000-0000000000aa"
GROUP = re.compile(r"^[a-zA-Z0-9._-]{1,99}$")  # the channel layer's rule


class GroupNameTests(SimpleTestCase):
    def test_asset_groups_are_distinct_from_vehicle_and_other_asset_groups(self):
        org, asset = (str(uuid.uuid4()) for _ in range(2))
        other = str(uuid.uuid4())
        self.assertNotEqual(
            asset_group(TEST_AGENCY_ID, org, asset), vehicle_group(TEST_AGENCY_ID, org, asset)
        )
        self.assertNotEqual(
            asset_group(TEST_AGENCY_ID, org, asset), asset_group(TEST_AGENCY_ID, org, other)
        )
        self.assertNotEqual(asset_group(TEST_AGENCY_ID, org, asset), asset_group(OTHER, org, asset))

    def test_the_same_identifiers_in_two_agencies_are_different_groups(self):
        org, vehicle, session = (str(uuid.uuid4()) for _ in range(3))
        self.assertNotEqual(
            vehicle_group(TEST_AGENCY_ID, org, vehicle), vehicle_group(OTHER, org, vehicle)
        )
        self.assertNotEqual(
            session_group(TEST_AGENCY_ID, org, session), session_group(OTHER, org, session)
        )
        self.assertNotEqual(
            vehicle_group(TEST_AGENCY_ID, org, vehicle), session_group(TEST_AGENCY_ID, org, vehicle)
        )

    def test_names_are_valid_channel_layer_groups(self):
        for name in (
            vehicle_group(TEST_AGENCY_ID, uuid.uuid4(), uuid.uuid4()),
            asset_group(TEST_AGENCY_ID, uuid.uuid4(), uuid.uuid4()),
            session_group(OTHER, uuid.uuid4(), uuid.uuid4()),
        ):
            self.assertRegex(name, GROUP)


class AgencyScopedDeliveryTests(TestCase):
    def test_a_hint_reaches_only_its_own_agencys_group(self):
        from cya.live_updates.publish import publish_vehicle_update

        layer = InMemoryChannelLayer()
        org, vehicle = str(uuid.uuid4()), str(uuid.uuid4())
        mine, theirs = (async_to_sync(layer.new_channel)() for _ in range(2))
        async_to_sync(layer.group_add)(vehicle_group(TEST_AGENCY_ID, org, vehicle), mine)
        async_to_sync(layer.group_add)(vehicle_group(OTHER, org, vehicle), theirs)
        with (
            mock.patch("cya.live_updates.publish.get_channel_layer", return_value=layer),
            self.captureOnCommitCallbacks(execute=True),
            transaction.atomic(),
        ):
            publish_vehicle_update(
                organization_id=org,
                vehicle_id=vehicle,
                event_id=str(uuid.uuid4()),
                kind="check.recorded",
            )
        self.assertEqual(async_to_sync(layer.receive)(mine)["vehicle_id"], vehicle)
        with self.assertRaises(TimeoutError):
            async_to_sync(_receive_now)(layer, theirs)

    def test_asset_hint_reaches_only_its_asset_group(self):
        from cya.live_updates.publish import publish_asset_update

        layer = InMemoryChannelLayer()
        org, asset = str(uuid.uuid4()), str(uuid.uuid4())
        mine, vehicle, other_agency = (async_to_sync(layer.new_channel)() for _ in range(3))
        async_to_sync(layer.group_add)(asset_group(TEST_AGENCY_ID, org, asset), mine)
        async_to_sync(layer.group_add)(vehicle_group(TEST_AGENCY_ID, org, asset), vehicle)
        async_to_sync(layer.group_add)(asset_group(OTHER, org, asset), other_agency)
        event_id = str(uuid.uuid4())
        with (
            mock.patch("cya.live_updates.publish.get_channel_layer", return_value=layer),
            self.captureOnCommitCallbacks(execute=True),
            transaction.atomic(),
        ):
            publish_asset_update(
                organization_id=org,
                asset_id=asset,
                event_id=event_id,
                kind="check.recorded",
            )
        message = async_to_sync(layer.receive)(mine)
        self.assertEqual(message["asset_id"], asset)
        self.assertEqual(message["event_id"], event_id)
        for channel in (vehicle, other_agency):
            with self.assertRaises(TimeoutError):
                async_to_sync(_receive_now)(layer, channel)


async def _receive_now(layer, channel):
    import asyncio

    return await asyncio.wait_for(layer.receive(channel), 0.2)


class AgencyScopedCacheTests(SimpleTestCase):
    def setUp(self):
        published_cache.clear()
        self.addCleanup(published_cache.clear)

    def test_an_entry_cached_in_one_agency_is_not_seen_in_another(self):
        from cya.routing import context

        key = str(uuid.uuid4())
        published_cache.remember(published_cache.item_requirement_map, [(key, "mine")])
        self.assertEqual(published_cache.lookup(published_cache.item_requirement_map, key), "mine")
        other = Selection(OTHER, "cyaa000000000000400080000000000000aa", routed=True)
        with mock.patch.object(context, "selected", return_value=other):
            self.assertIsNone(published_cache.lookup(published_cache.item_requirement_map, key))
        self.assertEqual(selected().agency_id, TEST_AGENCY_ID)
