"""Kit storage places and movement notes (SPEC 18.0.0 KMV-1, KMV-2; issue #607).

A move to unassigned stock may name a storage place, and any move may carry a note; both are
written to kit_movement, extending the move's kit_assignment_event. A move between storage
places is a new event that touches no vehicle, so obligations are unaffected (TIME-1a).
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction

from cya.checklists.models import KitInstance
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.kits.commands import (
    KitChanged,
    KitError,
    add_kit_instance,
    record_kit_assignment,
    storage_place_of,
)
from cya.kits.history import active_kits
from cya.kits.models import KitAssignmentEvent, KitMovement
from cya.kits.tests.support import KitCase


class KitMovementTests(KitCase):
    def setUp(self):
        super().setUp()
        self.kit_id = self.add_kit("Synthetic kit A").body["kit_id"]

    def events(self):
        return list(KitAssignmentEvent.objects.filter(kit_id=self.kit_id).order_by("sequence"))

    def to_stock(self, place=None, note=None, actor=None, **context):
        return record_kit_assignment(
            kit_id=self.kit_id,
            active=True,
            storage_place=place,
            note=note,
            **(context or self.context(actor or self.supervisor)),
        )

    def test_a_move_to_stock_records_its_storage_place_with_the_event(self):
        result = self.to_stock("Station 2 supply room", note="Restock after call")
        event = self.events()[-1]
        movement = KitMovement.objects.get()
        self.assertEqual(
            (movement.event_id, movement.kit_id, movement.storage_place, movement.note),
            (event.pk, self.kit_id, "Station 2 supply room", "Restock after call"),
        )
        self.assertEqual(
            (movement.command_id, movement.recorded_at, movement.actor_user_id),
            (event.command_id, event.recorded_at, self.supervisor.pk),
        )
        self.assertEqual((event.vehicle_id, event.active), (None, True))
        self.assertEqual(storage_place_of(event), "Station 2 supply room")
        audit = AuditEvent.objects.get(action="KIT_ASSIGNMENT_RECORD", outcome="SUCCEEDED")
        # No free text in audit snapshots: only that a place and a note were recorded.
        values = audit.new_snapshot["values"]
        self.assertEqual((values["has_storage_place"], values["has_note"]), (True, True))
        self.assertNotIn("Station 2", str(audit.new_snapshot))
        self.assertNotIn("Restock", str(audit.new_snapshot))
        self.assertNotIn("has_storage_place", audit.prior_snapshot["values"])
        self.assertEqual(result.body["vehicle_ids"], [str(self.vehicle.pk)])

    def test_moving_between_storage_places_is_a_new_event_that_touches_no_vehicle(self):
        self.to_stock("Station 2 supply room")
        with mock.patch("cya.kits.commands.reconcile_vehicle") as reconcile:
            result = self.to_stock("Station 3 shelf B")
            reconcile.assert_not_called()
        self.assertEqual(result.body["vehicle_ids"], [])
        first, second, third = self.events()
        self.assertEqual((third.prior_event_id, third.vehicle_id), (second.pk, None))
        self.assertEqual(storage_place_of(third), "Station 3 shelf B")
        audit = AuditEvent.objects.filter(action="KIT_ASSIGNMENT_RECORD").order_by("-id").first()
        self.assertTrue(audit.prior_snapshot["values"]["has_storage_place"])
        self.assertNotIn("Station", str(audit.prior_snapshot))
        # Clearing the place is a move too: the new event names no place.
        self.to_stock(None)
        self.assertIsNone(storage_place_of(self.events()[-1]))
        self.assertEqual(KitMovement.objects.count(), 2)

    def test_the_same_storage_place_is_nothing_to_record(self):
        self.to_stock("Station 2 supply room")
        for place in ("Station 2 supply room", "  Station 2 supply room  "):
            with self.subTest(place=place), self.assertRaises(KitError):
                self.to_stock(place)
        self.assertEqual(len(self.events()), 2)
        with self.assertRaises(KitError):  # a note alone does not move the kit
            self.to_stock("Station 2 supply room", note="Checked")
        self.assertEqual(len(self.events()), 2)

    def test_a_note_on_a_vehicle_move_is_recorded_without_a_place(self):
        self.move(self.kit_id, self.vehicle_b, storage_place=None, note="Swapped for unit B")
        movement = KitMovement.objects.get()
        self.assertEqual((movement.storage_place, movement.note), (None, "Swapped for unit B"))
        self.assertEqual(movement.event.vehicle_id, self.vehicle_b.pk)

    def move(self, kit_id, vehicle, actor=None, **extra):
        return record_kit_assignment(
            kit_id=kit_id,
            active=True,
            vehicle_id=str(vehicle.pk),
            compartment_id=str(self.compartment_of(vehicle).pk),
            **extra,
            **self.context(actor or self.supervisor),
        )

    def test_invalid_storage_input_writes_nothing(self):
        cases = {
            "place for a kit going onto a vehicle": lambda: self.move(
                self.kit_id, self.vehicle_b, storage_place="Shelf"
            ),
            "oversize place": lambda: self.to_stock("x" * 201),
            "oversize note": lambda: self.to_stock("Shelf", note="x" * 501),
            "place is not text": lambda: self.to_stock(42),
            "note is not text": lambda: self.to_stock("Shelf", note=["x"]),
        }
        for label, call in cases.items():
            with self.subTest(label), self.assertRaises(KitError):
                call()
        self.assertEqual(len(self.events()), 1)
        self.assertFalse(KitMovement.objects.exists())

    def test_a_deactivated_kit_has_no_storage_place(self):
        with self.assertRaises(KitError):
            record_kit_assignment(
                kit_id=self.kit_id,
                active=False,
                storage_place="Disposal cage",
                **self.context(self.supervisor),
            )
        self.assertEqual(len(self.events()), 1)
        self.deactivate(self.kit_id, note="Retired: damaged case")
        event = self.events()[-1]
        self.assertEqual((event.active, storage_place_of(event)), (False, None))
        self.assertEqual(KitMovement.objects.get(event=event).note, "Retired: damaged case")
        with self.assertRaises(KitError):  # already deactivated: nothing to record
            self.deactivate(self.kit_id)

    def deactivate(self, kit_id, **extra):
        return record_kit_assignment(
            kit_id=kit_id, active=False, **extra, **self.context(self.supervisor)
        )

    def test_a_stale_screen_records_no_storage_move(self):
        self.to_stock("Station 2 supply room")
        shown = str(self.events()[-1].pk)
        self.to_stock("Station 3 shelf B")  # changed after it was shown
        with self.assertRaises(KitChanged):
            record_kit_assignment(
                kit_id=self.kit_id,
                active=True,
                storage_place="Station 4 cage",
                expected_event_id=shown,
                **self.context(self.admin),
            )
        self.assertEqual(len(self.events()), 3)
        self.assertEqual(
            list(
                KitMovement.objects.order_by("recorded_at").values_list("storage_place", flat=True)
            ),
            ["Station 2 supply room", "Station 3 shelf B"],
        )

    def test_concurrent_storage_moves_serialize_into_one_timeline(self):
        self.to_stock("Station 2 supply room")
        shown = str(self.events()[-1].pk)
        meeting = Barrier(2)
        places = ["Station 3 shelf B", "Station 4 cage"]
        contexts = [self.context(self.supervisor), self.context(self.admin)]

        def run(index):
            meeting.wait(timeout=10)
            try:
                return record_kit_assignment(
                    kit_id=self.kit_id,
                    active=True,
                    storage_place=places[index],
                    expected_event_id=shown,
                    **contexts[index],
                )
            except KitError as error:  # KitChanged: the other move won
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(run, range(2)))
        self.assertEqual(sum(isinstance(o, KitChanged) for o in outcomes), 1)
        rows = self.events()
        self.assertEqual([e.sequence for e in rows], [1, 2, 3])
        self.assertEqual(KitMovement.objects.count(), 2)
        self.assertIn(storage_place_of(rows[-1]), places)

    def test_crew_may_not_and_nothing_is_written(self):
        with self.assertRaises(CommandDenied):
            self.to_stock("Station 2 supply room", actor=self.crew)
        self.assertEqual(len(self.events()), 1)
        self.assertFalse(KitMovement.objects.exists())

    def test_a_replay_adds_nothing_and_the_place_is_part_of_the_request(self):
        context = self.context(self.supervisor)
        first = self.to_stock("Station 2 supply room", **context)
        again = self.to_stock("Station 2 supply room", **context)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        other = self.to_stock("Station 3 shelf B", **context)  # same operation, other request
        self.assertTrue(other.operation_reused)
        self.assertEqual((len(self.events()), KitMovement.objects.count()), (2, 1))

    def test_storage_moves_leave_the_vehicles_kits_unchanged(self):
        # TIME-1a reads only kit_assignment_event: storage-only events change no vehicle's kits.
        self.to_stock("Station 2 supply room")
        at = self.events()[-1].effective_at
        before = active_kits(self.org.pk, self.vehicle.pk, self.slot, at)
        self.to_stock("Station 3 shelf B")
        self.to_stock("Station 4 cage")
        later = self.events()[-1].effective_at
        self.assertEqual(before, ())
        self.assertEqual(active_kits(self.org.pk, self.vehicle.pk, self.slot, later), ())
        self.assertEqual(active_kits(self.org.pk, self.vehicle_b.pk, self.slot, later), ())

    def test_a_kit_created_in_stock_may_name_its_storage_place(self):
        result = add_kit_instance(
            label="Synthetic stock kit",
            storage_place="Station 1 shelf A",
            **self.context(self.supervisor),
        )
        event = KitAssignmentEvent.objects.get(pk=result.body["event_id"])
        self.assertEqual((event.vehicle_id, storage_place_of(event)), (None, "Station 1 shelf A"))
        with self.assertRaises(KitError):
            add_kit_instance(
                label="Synthetic placed kit",
                vehicle_id=str(self.vehicle.pk),
                compartment_id=str(self.cabinet.pk),
                storage_place="Shelf",
                **self.context(self.supervisor),
            )
        self.assertFalse(KitInstance.objects.filter(label="Synthetic placed kit").exists())

    def test_kit_contents_never_become_inventory_records(self):
        # KMV-1: kits stay Ambulance checks records; moving one writes no Inventory table.
        tables = set(connection.introspection.table_names())
        inventory = {t for t in tables if t.startswith(("inventory_", "ledger_", "stock_"))}
        counts = {t: self._count(t) for t in inventory}
        self.to_stock("Station 2 supply room")
        self.assertEqual({t: self._count(t) for t in inventory}, counts)

    def _count(self, table):
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT COUNT(*) FROM `{table}`")
            return cursor.fetchone()[0]


class KitMovementDatabaseRuleTests(KitCase):
    """The table is append-only, and a row must extend its own command's event (migration 0004)."""

    def setUp(self):
        super().setUp()
        self.kit_id = self.add_kit("Synthetic kit A").body["kit_id"]
        record_kit_assignment(
            kit_id=self.kit_id,
            active=True,
            storage_place="Station 2 supply room",
            **self.context(self.supervisor),
        )
        self.movement = KitMovement.objects.get()

    def refused(self, sql, params=()):
        with self.assertRaises(DatabaseError) as caught, transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
        return caught.exception

    def test_rows_cannot_be_changed_or_deleted(self):
        for sql in (
            "UPDATE kit_movement SET storage_place='Elsewhere'",
            "DELETE FROM kit_movement",
        ):
            with self.subTest(sql=sql):
                self.assertIn("append-only", str(self.refused(sql)))
        self.movement.refresh_from_db()
        self.assertEqual(self.movement.storage_place, "Station 2 supply room")

    def test_a_storage_place_on_a_vehicle_event_is_refused(self):
        first = KitAssignmentEvent.objects.get(kit_id=self.kit_id, sequence=1)  # on vehicle A
        error = self.refused(
            "INSERT INTO kit_movement (id, organization_id, event_id, kit_id, storage_place, note,"
            " command_id, recorded_at, actor_user_id, actor_roles_at_time)"
            " VALUES (%s, %s, %s, %s, 'Shelf', NULL, %s, %s, %s, '[]')",
            (
                str(uuid4()),
                str(self.org.pk),
                str(first.pk),
                self.kit_id,
                str(first.command_id),
                first.recorded_at,
                str(first.actor_user_id),
            ),
        )
        self.assertIn("no storage place", str(error))

    def test_a_row_for_another_commands_event_is_refused(self):
        first = KitAssignmentEvent.objects.get(kit_id=self.kit_id, sequence=1)
        error = self.refused(
            "INSERT INTO kit_movement (id, organization_id, event_id, kit_id, storage_place, note,"
            " command_id, recorded_at, actor_user_id, actor_roles_at_time)"
            " VALUES (%s, %s, %s, %s, NULL, 'Late note', %s, %s, %s, '[]')",
            (
                str(uuid4()),
                str(self.org.pk),
                str(first.pk),
                self.kit_id,
                str(self.movement.command_id),
                self.movement.recorded_at,
                str(self.movement.actor_user_id),
            ),
        )
        self.assertIn("its own command", str(error))

    def test_a_row_must_say_something(self):
        # The first event has no movement row, so only the CHECK can refuse this one.
        first = KitAssignmentEvent.objects.get(kit_id=self.kit_id, sequence=1)
        error = self.refused(
            "INSERT INTO kit_movement (id, organization_id, event_id, kit_id, storage_place, note,"
            " command_id, recorded_at, actor_user_id, actor_roles_at_time)"
            " VALUES (%s, %s, %s, %s, NULL, NULL, %s, %s, %s, '[]')",
            (
                str(uuid4()),
                str(self.org.pk),
                str(first.pk),
                self.kit_id,
                str(first.command_id),
                first.recorded_at,
                str(first.actor_user_id),
            ),
        )
        self.assertEqual(error.args[0], 4025)  # CHECK constraint failed
        self.assertIn("kitmove_says_something", str(error))
