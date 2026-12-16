"""Storage hierarchy commands: authorization, validation, cycle and historical state."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from cya.checklists.tests.support import ChecklistCase, InventoryAuditCleanup
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory.commands import (
    create_location,
    move_location,
    rename_location,
    restore_location,
    retire_location,
)
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import StorageLocation, StorageLocationEvent
from cya.routing.modules import INVENTORY, test_agency_modules


class StorageLocationCommandTests(InventoryAuditCleanup, ChecklistCase):
    def setUp(self):
        super().setUp()
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))

    def invoke(self, command, **kwargs):
        with test_agency_modules({INVENTORY}):
            return command(**kwargs)

    def create(self, name, parent_id=None, actor=None, **extra):
        return self.invoke(
            create_location,
            name=name,
            parent_id=parent_id,
            **{**self.context(actor or self.admin), **extra},
        )

    def grant_storage(self, location_id, effect):
        with test_agency_modules({INVENTORY}):
            return set_inventory_grant(
                built_in_role="ADMINISTRATOR",
                permission="manage_storage",
                location_id=location_id,
                effect=effect,
                **self.context(self.admin),
            )

    def test_nested_locations_keep_stable_identity_and_each_change_in_history(self):
        station = self.create("Station 2").body["location_id"]
        cabinet = self.create("Cabinet B", station).body["location_id"]
        self.invoke(
            rename_location, location_id=cabinet, name="Cabinet C", **self.context(self.admin)
        )
        self.invoke(move_location, location_id=cabinet, parent_id=None, **self.context(self.admin))
        self.invoke(retire_location, location_id=cabinet, **self.context(self.admin))
        self.invoke(restore_location, location_id=cabinet, **self.context(self.admin))

        row = StorageLocation.objects.get(pk=cabinet)
        events = list(StorageLocationEvent.objects.filter(location_id=cabinet).order_by("sequence"))
        created_audit = AuditEvent.objects.get(command=events[0].command, outcome="SUCCEEDED")
        self.assertEqual(
            created_audit.new_snapshot,
            {
                "schema_version": 1,
                "values": {"location_created": True, "kind": "ORDINARY"},
            },
        )
        self.assertEqual(row.name, "Cabinet C")
        self.assertIsNone(row.parent_id)
        self.assertEqual(
            [event.event_type for event in events],
            ["CREATED", "RENAMED", "MOVED", "RETIRED", "RESTORED"],
        )
        self.assertEqual(events[0].parent_id_at_time, station)
        self.assertEqual(events[1].name, "Cabinet C")
        self.assertEqual(events[2].parent_id_at_time, None)
        self.assertEqual([event.sequence for event in events], [1, 2, 3, 4, 5])
        self.assertEqual(events[0].actor_user_id, str(self.admin.pk))
        self.assertEqual(events[0].actor_custom_roles_at_time, [])
        self.assertEqual(events[0].command.command_type, "STORAGE_LOCATION_CREATE")
        self.assertEqual(events[0].recorded_at, events[0].command.recorded_at)

    def test_hierarchy_can_have_arbitrary_depth(self):
        ids = []
        parent_id = None
        for name in ("Station", "Room", "Cabinet", "Shelf", "Bin"):
            parent_id = self.create(name, parent_id).body["location_id"]
            ids.append(parent_id)
        current = StorageLocation.objects.get(pk=ids[-1])
        depth = 0
        while current.parent_id:
            depth += 1
            current = current.parent
        self.assertEqual(depth, 4)

    def test_moves_that_create_a_cycle_are_refused(self):
        ancestor = self.create("A").body["location_id"]
        child = self.create("B", ancestor).body["location_id"]
        with self.assertRaises(CommandRefused):
            self.invoke(
                move_location,
                location_id=ancestor,
                parent_id=child,
                **self.context(self.admin),
            )
        self.assertIsNone(StorageLocation.objects.get(pk=ancestor).parent_id)

    def test_move_requires_storage_access_at_both_old_and_new_parent(self):
        old_parent = self.create("Station 2").body["location_id"]
        cabinet = self.create("Cabinet B", old_parent).body["location_id"]
        new_parent = self.create("Station 3").body["location_id"]
        self.grant_storage(cabinet, "ALLOW")
        self.grant_storage(new_parent, "ALLOW")
        self.grant_storage(None, "DENY")

        with self.assertRaises(CommandDenied):
            self.invoke(
                move_location,
                location_id=cabinet,
                parent_id=new_parent,
                **self.context(self.admin),
            )
        self.assertEqual(StorageLocation.objects.get(pk=cabinet).parent_id, old_parent)

    def test_rename_retire_and_restore_require_parent_storage_scope(self):
        rename_parent = self.create("Rename parent").body["location_id"]
        rename_target = self.create("Rename target", rename_parent).body["location_id"]
        retire_parent = self.create("Retire parent").body["location_id"]
        retire_target = self.create("Retire target", retire_parent).body["location_id"]
        restore_parent = self.create("Restore parent").body["location_id"]
        restore_target = self.create("Restore target", restore_parent).body["location_id"]
        self.invoke(retire_location, location_id=restore_target, **self.context(self.admin))
        for location_id in (rename_target, retire_target, restore_target):
            self.grant_storage(location_id, "ALLOW")
        self.grant_storage(None, "DENY")

        for command, location_id, extra in (
            (rename_location, rename_target, {"name": "Changed"}),
            (retire_location, retire_target, {}),
            (restore_location, restore_target, {}),
        ):
            with self.subTest(command=command.__name__), self.assertRaises(CommandDenied):
                self.invoke(command, location_id=location_id, **extra, **self.context(self.admin))

    def test_unprivileged_user_cannot_probe_location_existence(self):
        existing = self.create("Private location").body["location_id"]
        missing = str(uuid4())
        for location_id in (existing, missing):
            with self.subTest(location_id=location_id), self.assertRaises(CommandDenied):
                self.invoke(
                    rename_location,
                    location_id=location_id,
                    name="New name",
                    **self.context(self.supervisor),
                )
        with self.assertRaises(CommandRefused) as caught:
            self.invoke(
                rename_location,
                location_id=missing,
                name="New name",
                **self.context(self.admin),
            )
        self.assertEqual(caught.exception.reason_code, "LOCATION_NOT_FOUND")

    def test_name_validation_and_sibling_uniqueness(self):
        self.create("A")
        for name in ("", "  ", "X" * 201, None):
            with self.subTest(name=name), self.assertRaises(CommandRefused):
                self.create(name)
        with self.assertRaises(CommandRefused):
            self.create("A")
        with self.assertRaises(CommandRefused):
            self.create("Invalid kind", kind=[])

    def test_cross_organization_parent_is_not_visible(self):
        other = type(self.org).objects.create(name="Other agency", station_zone="UTC")
        foreign = StorageLocation.objects.create(organization=other, name="Foreign")
        with self.assertRaises(CommandRefused):
            self.create("Child", str(foreign.pk))
        self.assertFalse(
            StorageLocation.objects.filter(organization=self.org, name="Child").exists()
        )

    def test_audit_target_trigger_rejects_cross_organization_locations(self):
        other = type(self.org).objects.create(name="Other agency", station_zone="UTC")
        foreign = StorageLocation.objects.create(organization=other, name="Foreign")
        with self.assertRaises(DatabaseError), transaction.atomic():
            AuditEvent.objects.create(
                organization=self.org,
                request_attempt_id=uuid4(),
                actor_user=self.admin,
                roles_at_time=["ADMINISTRATOR"],
                action="STORAGE_LOCATION_CREATE",
                outcome="SUCCEEDED",
                correlation_id=uuid4(),
                target_type="STORAGE_LOCATION",
                target_id=foreign.pk,
                recorded_at=timezone.now(),
            )

    def test_non_administrator_cannot_manage_storage(self):
        with self.assertRaises(CommandDenied):
            self.create("Denied", actor=self.supervisor)
        self.assertFalse(StorageLocation.objects.filter(organization=self.org).exists())

    def test_parent_cannot_be_moved_under_itself(self):
        location = self.create("A").body["location_id"]
        context = self.context(self.admin)
        with self.assertRaises(CommandRefused) as caught:
            self.invoke(
                move_location,
                location_id=location,
                parent_id=location,
                **context,
            )
        self.assertEqual(caught.exception.reason_code, "LOCATION_CYCLE")
        self.assertTrue(
            AuditEvent.objects.filter(
                organization=self.org,
                request_attempt_id=context["request_attempt_id"],
                action="STORAGE_LOCATION_MOVE",
                outcome="FAILED",
                reason_code="LOCATION_CYCLE",
            ).exists()
        )

        with self.assertRaises(CommandDenied):
            self.invoke(
                move_location,
                location_id=location,
                parent_id=location,
                **self.context(self.supervisor),
            )

        with test_agency_modules(set()):
            with self.assertRaises(CommandDenied):
                move_location(
                    location_id=location,
                    parent_id=location,
                    **self.context(self.admin),
                )

    def test_nonempty_parent_cannot_be_retired(self):
        parent = self.create("Station").body["location_id"]
        self.create("Cabinet", parent)
        with self.assertRaises(CommandRefused):
            self.invoke(retire_location, location_id=parent, **self.context(self.admin))

    def test_a_location_within_an_open_count_scope_is_not_retired(self):
        # Issue #598 (STO-2, CNT-1): an empty location beneath an open count session's scope
        # location keeps its state until the session finishes or is cancelled.
        from cya.inventory import counts
        from cya.testing.counts import record_session

        station = self.create("Station").body["location_id"]
        cabinet = self.create("Cabinet", station).body["location_id"]
        session = record_session(
            organization=self.org,
            user=self.admin,
            location=StorageLocation.objects.get(pk=station),
        )
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(retire_location, location_id=cabinet, **self.context(self.admin))
        self.assertEqual(raised.exception.reason_code, "LOCATION_HAS_OPEN_COUNT")
        self.invoke(
            counts.cancel_count,
            count_id=str(session.pk),
            revision=1,
            reason="Synthetic",
            **self.context(self.admin),
        )
        self.invoke(retire_location, location_id=cabinet, **self.context(self.admin))

    def test_location_events_are_append_only_in_the_database(self):
        location = self.create("Station").body["location_id"]
        event = StorageLocationEvent.objects.get(location_id=location)
        with self.assertRaises(DatabaseError):
            StorageLocationEvent.objects.filter(pk=event.pk).update(name="Tampered")
        with self.assertRaises(DatabaseError):
            StorageLocationEvent.objects.filter(pk=event.pk).delete()
        self.assertTrue(StorageLocationEvent.objects.filter(pk=event.pk).exists())

    def test_concurrent_same_sibling_name_has_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")

        def create(actor):
            try:
                return self.create("Same name", actor=actor)
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, CommandRefused) for result in results), 1)
        self.assertEqual(
            StorageLocation.objects.filter(organization=self.org, name="Same name").count(), 1
        )
