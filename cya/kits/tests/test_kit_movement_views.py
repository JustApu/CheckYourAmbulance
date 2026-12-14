"""Storage places and movement history on the kit locations page (SPEC 18.0.0 KMV-2, #607)."""

import html
import re

from django.test import override_settings

from cya.accounts.models import Organization
from cya.checklists.models import KitInstance
from cya.kits.commands import add_kit_instance, record_kit_assignment
from cya.kits.models import KitAssignmentEvent, KitMovement
from cya.kits.tests.test_kit_admin_views import KitAdminCase
from cya.testing.role_http import real_collaborator_settings

URL = "/administration/kit-instances/locations/"


@override_settings(**real_collaborator_settings())
class KitStoragePageTests(KitAdminCase):
    def setUp(self):
        super().setUp()
        self.client_, _ = self.harness.sign_in("officer")
        self.on_a = add_kit_instance(
            label="Synthetic kit on A",
            vehicle_id=str(self.vehicle.pk),
            compartment_id=str(self.compartment_of(self.vehicle).pk),
            definition_id=self.definition,
            **self.context(self.supervisor),
        ).body["kit_id"]
        self.in_stock = add_kit_instance(
            label="Synthetic stock kit",
            definition_id=self.definition,
            storage_place="Station 2 supply room",
            **self.context(self.supervisor),
        ).body["kit_id"]

    def latest(self, kit_id):
        return KitAssignmentEvent.objects.filter(kit_id=kit_id).order_by("-sequence").first()

    def save(self, kit_id, target, **fields):
        return self.post(
            self.client_,
            URL,
            stage="save",
            kit_id=kit_id,
            expected_event=str(self.latest(kit_id).pk),
            target=target,
            **fields,
        )

    def text(self, response):
        return html.unescape(re.sub(r"\s+", " ", response.content.decode()))

    def test_the_list_shows_and_searches_the_storage_place(self):
        page = self.text(self.client_.get(URL))
        self.assertIn("Current location: Unassigned stock, stored at Station 2 supply room", page)
        found = self.client_.get(URL, {"q": "supply room"})
        self.assertIn("Synthetic stock kit", self.text(found))
        self.assertNotIn("Synthetic kit on A</h3>", found.content.decode())

    def test_moving_a_kit_to_stock_with_a_place_and_note(self):
        response = self.save(
            self.on_a, "stock", storage_place=" Station 3 shelf B ", note="Unit out for repair"
        )
        self.assertEqual(response.status_code, 302)
        movement = KitMovement.objects.get(event=self.latest(self.on_a))
        self.assertEqual(
            (movement.storage_place, movement.note), ("Station 3 shelf B", "Unit out for repair")
        )
        page = self.text(self.client_.get(response["Location"]))
        self.assertIn(
            "Saved: Synthetic kit on A is now in unassigned stock, stored at Station 3 shelf B.",
            page,
        )

    def test_moving_between_storage_places_and_refusing_the_same_place(self):
        same = self.save(self.in_stock, "stock", storage_place="Station 2 supply room")
        self.assertContains(same, "Nothing to save", status_code=400)
        moved = self.save(self.in_stock, "stock", storage_place="Station 4 cage")
        self.assertEqual(moved.status_code, 302)
        self.assertEqual(
            KitMovement.objects.get(event=self.latest(self.in_stock)).storage_place,
            "Station 4 cage",
        )

    def test_a_place_typed_for_a_vehicle_move_is_ignored(self):
        target = f"{self.vehicle.pk}:{self.compartment_of(self.vehicle).pk}"
        response = self.save(self.in_stock, target, storage_place="Station 2 supply room")
        self.assertEqual(response.status_code, 302)
        event = self.latest(self.in_stock)
        self.assertEqual(event.vehicle_id, self.vehicle.pk)
        self.assertFalse(KitMovement.objects.filter(event=event).exists())

    def test_an_oversize_place_is_refused_and_kept_in_the_form(self):
        response = self.save(self.on_a, "stock", storage_place="x" * 201)
        self.assertContains(response, "a storage place can be at most 200", status_code=400)
        self.assertEqual(self.latest(self.on_a).sequence, 1)

    def test_movement_history_lists_each_move_newest_first(self):
        record_kit_assignment(
            kit_id=self.on_a,
            active=True,
            storage_place="Station 3 shelf B",
            note="Unit out for repair",
            **self.context(self.supervisor),
        )
        page = self.text(self.client_.get(URL, {"history": self.on_a}))
        self.assertIn("Movement history of Synthetic kit on A", page)
        newest = page.index("Unassigned stock, stored at Station 3 shelf B")
        oldest = page.index("Created. ")
        self.assertLess(newest, oldest)
        self.assertIn("Note: Unit out for repair", page)
        self.assertIn('aria-labelledby="kit-history-heading-', page)
        closed = self.text(self.client_.get(URL))
        self.assertNotIn("Movement history of", closed)

    def test_another_organizations_kit_has_no_history_here(self):
        other = Organization.objects.create(name="Synthetic other org", station_zone="UTC")
        foreign = KitInstance.objects.create(organization=other, label="Synthetic foreign kit")
        response = self.client_.get(URL, {"history": str(foreign.pk), "q": "foreign"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Synthetic foreign kit", response.content.decode())
        self.assertNotIn("Movement history of", self.text(response))

    def test_crew_cannot_open_the_page_or_its_history(self):
        crew, _ = self.harness.sign_in(self.crew.idp_subject)
        self.assertEqual(crew.get(URL, {"history": self.on_a}).status_code, 403)
