"""Safe narrative projection of immutable Inventory audit events (issue #793)."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from cya.inventory import activity_feed


def audit(**changes):
    values = {
        "organization_id": "org",
        "recorded_at": datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc),
        "actor_user_id": None,
        "actor_user": None,
        "service_identity": None,
        "job_key": None,
        "target_type": None,
        "target_id": None,
        "action": "UNKNOWN_INTERNAL_ACTION",
        "outcome": "SUCCEEDED",
        "new_snapshot": None,
    }
    return SimpleNamespace(**(values | changes))


class ActivityProjectionTests(SimpleTestCase):
    def test_unknown_malformed_event_is_a_safe_fallback(self):
        event = audit(
            action="SECRET_INTERNAL_ACTION",
            new_snapshot={"schema_version": 1, "values": []},
        )
        with patch("cya.inventory.activity_feed.StorageLocation.objects.filter") as locations:
            found = activity_feed.project_event(event, Mock(), timezone.utc)
        locations.assert_not_called()
        self.assertEqual(found.description, "Inventory activity recorded")
        self.assertEqual(found.actor, "Unknown actor")
        self.assertNotIn("SECRET_INTERNAL_ACTION", repr(found))

    def test_system_and_human_actors_are_named_without_service_identifiers(self):
        system = audit(service_identity="private-worker-name", job_key="secret-job")
        human = audit(
            actor_user_id="user-id",
            actor_user=SimpleNamespace(
                display_name="Synthetic Manager", email="hidden@example.test"
            ),
        )
        self.assertEqual(activity_feed._actor(system), "Automated task")
        self.assertEqual(activity_feed._actor(human), "Synthetic Manager")
        self.assertNotIn("private-worker-name", activity_feed._actor(system))
        self.assertNotIn("hidden@example.test", activity_feed._actor(human))

    def test_known_event_uses_a_human_label_and_current_visible_location(self):
        event = audit(
            action="INVENTORY_RECEIPT_POST",
            new_snapshot={"schema_version": 1, "values": {"location_id": "location"}},
        )
        location = SimpleNamespace(pk="location", name="Synthetic Station")
        access = Mock()
        access.may.return_value = True
        with (
            patch(
                "cya.inventory.activity_feed.StorageLocation.objects.filter",
                return_value=[location],
            ),
            patch("cya.inventory.activity_feed._line_details", return_value=()),
        ):
            found = activity_feed.project_event(event, access, timezone.utc)
        self.assertEqual(found.description, "Stock received")
        self.assertEqual(found.details, ("At Synthetic Station",))
        self.assertIn("2026-12-26", found.at)
        self.assertNotIn("INVENTORY_RECEIPT_POST", repr(found))

    def test_no_visible_location_hides_the_known_stock_action(self):
        event = audit(
            action="INVENTORY_WITHDRAWAL_POST",
            new_snapshot={"schema_version": 1, "values": {"location_id": "hidden"}},
        )
        access = Mock()
        access.may.return_value = False
        with patch(
            "cya.inventory.activity_feed.StorageLocation.objects.filter",
            return_value=[SimpleNamespace(pk="hidden", name="Secret Station")],
        ):
            self.assertIsNone(activity_feed.project_event(event, access, timezone.utc))

    def test_transfer_with_only_one_visible_location_is_omitted(self):
        event = audit(
            action="INVENTORY_TRANSFER_DISPATCH",
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "source_location_id": "visible",
                    "destination_location_id": "hidden",
                    "lines": [],
                },
            },
        )
        locations = [
            SimpleNamespace(pk="visible", name="Visible Station"),
            SimpleNamespace(pk="hidden", name="Hidden Station"),
        ]
        access = Mock()
        access.may.side_effect = lambda _permission, location_id: location_id == "visible"
        with patch(
            "cya.inventory.activity_feed.StorageLocation.objects.filter",
            return_value=locations,
        ):
            self.assertIsNone(activity_feed.project_event(event, access, timezone.utc))
    def test_line_details_use_permitted_human_labels_and_never_snapshot_costs_or_ids(self):
        event = audit(
            action="INVENTORY_RECEIPT_POST",
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "lines": [
                        {
                            "item_id": "item-id",
                            "variant_id": "variant-id",
                            "location_id": "location",
                            "base_quantity": 4,
                            "unit_cost": "99999.00",
                        }
                    ]
                },
            },
        )
        location = SimpleNamespace(pk="location", name="Synthetic Station")
        item = SimpleNamespace(
            pk="item-id",
            name="Synthetic gloves",
            base_unit="pair",
            internal_id="SKU-SECRET",
        )
        variant = SimpleNamespace(pk="variant-id", attributes={"Size": "M"})
        access = Mock()
        access.may.return_value = True
        with (
            patch(
                "cya.inventory.activity_feed.StorageLocation.objects.filter",
                return_value=[location],
            ),
            patch("cya.inventory.activity_feed.CatalogItem.objects.filter", return_value=[item]),
            patch(
                "cya.inventory.activity_feed.CatalogVariant.objects.filter",
                return_value=[variant],
            ),
        ):
            found = activity_feed.project_event(event, access, timezone.utc)
        self.assertEqual(
            found.details,
            ("Synthetic gloves · Size: M · per pair, 4 pair at Synthetic Station",),
        )
        self.assertNotIn("SKU-SECRET", repr(found))
        self.assertNotIn("99999", repr(found))

    def test_activity_permission_is_checked_before_any_audit_read(self):
        user = object()
        with (
            patch("cya.inventory.activity_feed.reports.available_reports", return_value={}),
            patch("cya.inventory.activity_feed.reports._user_activity_queryset") as query,
        ):
            self.assertEqual(activity_feed.events_for(user), ((), False))
        query.assert_not_called()

    def test_dashboard_preview_filters_visible_events_before_its_three_event_limit(self):
        raw = [audit(job_key=f"job-{index}") for index in range(5)]
        projected = [None] + [
            activity_feed.Activity("time", "Manager", f"Event {i}", (), "Completed")
            for i in range(4)
        ]

        class EventQuery:
            def select_related(self, *_fields):
                return self

            def order_by(self, *_fields):
                return self

            def __getitem__(self, _slice):
                return raw

        queryset = EventQuery()
        user = SimpleNamespace(
            organization_id="org",
            organization=SimpleNamespace(station_zone="UTC"),
        )
        with (
            patch(
                "cya.inventory.activity_feed.reports.available_reports",
                return_value={"user_activity": "User activity"},
            ),
            patch(
                "cya.inventory.activity_feed.reports._user_activity_queryset",
                return_value=queryset,
            ),
            patch("cya.inventory.activity_feed.Access"),
            patch(
                "cya.inventory.activity_feed.project_event",
                side_effect=projected,
            ) as project,
        ):
            events, more = activity_feed.events_for(user, preview=True)
        self.assertEqual(
            [event.description for event in events], ["Event 0", "Event 1", "Event 2"]
        )
        self.assertTrue(more)
        self.assertEqual(project.call_count, 5)


