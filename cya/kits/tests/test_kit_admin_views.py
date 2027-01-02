"""Physical kit administration screens over HTTP (issue #273)."""

import re
import uuid

from django.test import override_settings

from cya.checklists.models import Compartment, KitInstance, Vehicle
from cya.kits.commands import add_kit_instance
from cya.kits.definitions import (
    create_kit_definition,
    publish_kit_definition_version,
    save_kit_definition_draft,
    set_kit_definition_active,
)
from cya.kits.models import (
    KitAssignmentEvent,
    KitDefinition,
    KitInstanceDefinition,
)
from cya.kits.positions import add_position
from cya.kits.tests.support import KitCase
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings


class KitAdminCase(KitCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)
        self.definition = create_kit_definition(
            key="jump-kit", label="Synthetic jump kit", **self.context()
        ).body["definition_id"]
        version = save_kit_definition_draft(
            definition_id=self.definition,
            contents=[
                {
                    "item_id": str(self.kit_item.pk),
                    "display_order": 1,
                    "kind": "QUANTITY",
                    "expected_quantity": 2,
                    "allowed_outcomes": ["PASSED", "FAILED"],
                }
            ],
            **self.context(),
        ).body["version_id"]
        publish_kit_definition_version(version_id=version, **self.context())

    def csrf(self, client, url):
        page = client.get(url)
        return re.search(
            r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()
        ).group(1)

    def post(self, client, url, **fields):
        fields.setdefault("operation_id", str(uuid.uuid4()))
        return client.post(url, {"csrfmiddlewaretoken": self.csrf(client, url), **fields})


@override_settings(**real_collaborator_settings())
class KitListRoutesRetiredTests(KitAdminCase):
    def test_expected_count_editor_routes_are_removed(self):
        client, _ = self.harness.sign_in("supervisor")
        for url in (
            "/administration/kit-lists/",
            f"/administration/kit-lists/{self.vehicle.pk}/",
        ):
            with self.subTest(url=url):
                self.assertEqual(client.get(url).status_code, 404)


@override_settings(**real_collaborator_settings())
class KitInstancePageTests(KitAdminCase):
    def setUp(self):
        super().setUp()
        self.client_, _ = self.harness.sign_in("officer")  # a Supply Officer may manage kits
        self.inventory_url = "/administration/kit-instances/"
        self.url = f"/administration/kit-instances/{self.vehicle.pk}/"

    def test_crew_is_refused(self):
        client, _ = self.harness.sign_in("crew")
        self.assertEqual(client.get(self.inventory_url).status_code, 403)
        self.assertEqual(client.get(self.url).status_code, 403)

    def test_a_supply_officer_creates_a_kit_in_stock_then_assigns_it(self):
        added = self.post(
            self.client_,
            self.inventory_url,
            stage="create",
            definition_id=self.definition,
            label="Synthetic jump kit 1",
        )
        self.assertEqual(added.status_code, 302)
        kit = KitInstance.objects.get(label="Synthetic jump kit 1")
        self.assertIsNone(kit.vehicle_id)
        self.assertIsNone(kit.compartment_id)
        self.assertEqual(
            str(KitInstanceDefinition.objects.get(kit=kit).definition_id), self.definition
        )
        page = self.client_.get(self.inventory_url)
        self.assertContains(page, "Synthetic jump kit 1")
        self.assertContains(page, 'aria-labelledby="create-kit-heading" class="admin-form"')

        assignment_page = self.client_.get(self.url)
        self.assertContains(assignment_page, "Assign a physical kit from stock")
        self.assertContains(assignment_page, "Synthetic jump kit 1 — Synthetic jump kit")
        assigned = self.post(
            self.client_,
            self.url,
            stage="assign",
            kit_id=str(kit.pk),
            compartment_id=str(self.cabinet.pk),
        )
        self.assertEqual(assigned.status_code, 302)
        kit.refresh_from_db()
        self.assertEqual((kit.vehicle_id, kit.compartment_id), (self.vehicle.pk, self.cabinet.pk))
        self.assertEqual(
            list(
                KitAssignmentEvent.objects.filter(kit=kit)
                .order_by("sequence")
                .values_list("active", "vehicle_id", "compartment_id")
            ),
            [(True, None, None), (True, self.vehicle.pk, self.cabinet.pk)],
        )

        returned = self.post(self.client_, self.url, stage="stock", kit_id=str(kit.pk))
        self.assertEqual(returned.status_code, 302)
        kit.refresh_from_db()
        self.assertIsNone(kit.vehicle_id)
        self.assertIsNone(kit.compartment_id)
        self.assertEqual(KitAssignmentEvent.objects.filter(kit=kit).count(), 3)

        missing = self.post(
            self.client_,
            self.inventory_url,
            stage="create",
            definition_id="",
            label="No type",
        )
        self.assertContains(missing, "choose the kit type", status_code=400)

    def test_with_no_kit_type_the_page_says_who_adds_one(self):
        # Issue #235 E1: no empty "(choose)" list; the page says what is missing and who adds it.
        set_kit_definition_active(
            definition_id=self.definition, active=False, **self.context(self.supervisor)
        )
        page = self.client_.get(self.inventory_url)
        self.assertContains(page, "No active kit types are available.")
        self.assertContains(page, "A Supervisor or Administrator adds kit types in Kit definitions")
        self.assertNotContains(page, 'href="/administration/kit-definitions/"')
        supervisor, _ = self.harness.sign_in("supervisor")
        self.assertContains(
            supervisor.get(self.inventory_url),
            '<a href="/administration/kit-definitions/">Kit definitions</a>',
        )

    def test_with_no_compartment_the_page_says_who_adds_one(self):
        bare = Vehicle.objects.create(organization=self.org, display_name="Synthetic bare")
        url = f"/administration/kit-instances/{bare.pk}/"
        add_kit_instance(
            label="Synthetic stock kit",
            definition_id=self.definition,
            **self.context(self.supervisor),
        )
        page = self.client_.get(url)
        self.assertContains(page, "This vehicle has no compartments.")
        self.assertNotContains(page, 'name="stage" value="assign"')
        self.assertNotContains(page, f'href="/administration/positions/{bare.pk}/"')
        supervisor, _ = self.harness.sign_in("supervisor")
        self.assertContains(
            supervisor.get(url),
            f'<a href="/administration/positions/{bare.pk}/">Compartments and systems</a>',
        )

    def test_only_a_canonical_uuid_v4_operation_id_is_accepted(self):
        # A v1 or non-canonical id is refused rather than rewritten into some other
        # idempotency key (PR #170 review, applied to the shared helper).
        for other in (
            "not-a-uuid",
            "6ba7b810-9dad-11d1-80b4-00c04fd430c8",  # version 1
            str(uuid.uuid4()).upper(),
            "{" + str(uuid.uuid4()) + "}",
        ):
            with self.subTest(operation_id=other):
                response = self.post(
                    self.client_,
                    self.inventory_url,
                    stage="create",
                    definition_id=self.definition,
                    label="Synthetic jump kit 2",
                    operation_id=other,
                )
                self.assertEqual(response.status_code, 400)
        self.assertFalse(KitInstance.objects.filter(label="Synthetic jump kit 2").exists())

    def test_the_old_vehicle_chooser_leads_to_every_physical_kit(self):
        # Issue #894: one list of kits; each kit's vehicle links to that vehicle's own kits.
        chooser = self.client_.get("/administration/kit-instances/vehicles/")
        self.assertRedirects(chooser, "/administration/kit-instances/locations/")
        kit = self.placed("Synthetic kit A")
        listing = self.client_.get(chooser["Location"])
        self.assertContains(listing, kit.label)
        self.assertContains(listing, f'href="{self.url}"')
        self.assertContains(listing, f'href="{self.inventory_url}"')

    def placed(self, label, compartment=None):
        return KitInstance.objects.get(
            pk=add_kit_instance(
                label=label,
                definition_id=self.definition,
                vehicle_id=str(self.vehicle.pk),
                compartment_id=str((compartment or self.cabinet).pk),
                **self.context(self.supervisor),
            ).body["kit_id"]
        )

    def shelf(self):
        slot = add_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            label="Synthetic shelf",
            key="synthetic-shelf",
            **self.context(self.supervisor),
        ).body["stable_slot_id"]
        return Compartment.objects.get(vehicle=self.vehicle, stable_slot_id=slot)

    def latest(self, kit):
        return KitAssignmentEvent.objects.filter(kit=kit).order_by("-sequence").first()

    def test_a_kit_moves_within_its_vehicle_without_touching_others_of_its_type(self):
        first, second = self.placed("Synthetic kit A"), self.placed("Synthetic kit B")
        shelf = self.shelf()
        seen = str(self.latest(first).pk)
        page = self.client_.get(self.url)
        self.assertContains(page, 'name="stage" value="place"', count=2)
        self.assertContains(page, f'name="expected_event" value="{seen}"')
        fields = {"stage": "place", "kit_id": str(first.pk), "compartment_id": str(shelf.pk)}
        operation = str(uuid.uuid4())
        for _attempt in ("saved", "the same form resubmitted"):
            moved = self.post(
                self.client_, self.url, expected_event=seen, operation_id=operation, **fields
            )
            self.assertEqual(moved.status_code, 302)
            self.assertEqual(moved["Location"], f"{self.url}?saved=place")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.compartment_id, shelf.pk)
        self.assertEqual(second.compartment_id, self.cabinet.pk)
        self.assertEqual(KitAssignmentEvent.objects.filter(kit=first).count(), 2)

        # The same form again, seen from before the move, is refused; so is a move to where it is.
        stale = self.post(
            self.client_,
            self.url,
            expected_event=seen,
            **{**fields, "compartment_id": str(self.cabinet.pk)},
        )
        self.assertContains(stale, "was moved since the page loaded", status_code=409)
        same = self.post(
            self.client_, self.url, expected_event=str(self.latest(first).pk), **fields
        )
        self.assertContains(same, "already in that compartment", status_code=400)
        self.assertEqual(KitAssignmentEvent.objects.filter(kit=first).count(), 2)

    def test_a_kit_does_not_move_to_another_vehicles_compartment_or_by_crew(self):
        kit = self.placed("Synthetic kit A")
        fields = {
            "stage": "place",
            "kit_id": str(kit.pk),
            "expected_event": str(self.latest(kit).pk),
        }
        other = self.compartment_of(self.vehicle_b)
        refused = self.post(self.client_, self.url, compartment_id=str(other.pk), **fields)
        self.assertEqual(refused.status_code, 400)
        crew, _ = self.harness.sign_in("crew")
        token = self.csrf(self.client_, self.url)
        denied = crew.post(
            self.url, {"csrfmiddlewaretoken": token, "compartment_id": str(other.pk), **fields}
        )
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(KitAssignmentEvent.objects.filter(kit=kit).count(), 1)

    def test_a_supply_officers_workspace_has_only_the_kits_tab(self):
        page = self.client_.get(self.url).content.decode()
        tabs = re.search(r'<nav class="vehicle-tabs".*?</nav>', page, re.S).group(0)
        self.assertEqual(re.findall(r'href="([^"]+)"', tabs), [self.url])
        self.assertIn('aria-current="page"', tabs)
        self.assertIn('href="/administration/kit-instances/locations/"', page)
        self.assertNotIn('href="/administration/vehicles/"', page)


@override_settings(**real_collaborator_settings())
class ReusedOperationIdTests(KitAdminCase):
    """A form's operation id reused for a different change saves nothing (issue #297).

    run_command replays the earlier receipt for the same user with operation_reused=True and
    applies nothing; the page must say so (409), not redirect as if it saved.
    """

    def setUp(self):
        super().setUp()
        self.client_, _ = self.harness.sign_in("officer")
        self.inventory_url = "/administration/kit-instances/"
        self.url = f"/administration/kit-instances/{self.vehicle.pk}/"

    def kit(self, label, vehicle=None):
        placement = (
            {"vehicle_id": str(vehicle.pk), "compartment_id": str(self.compartment_of(vehicle).pk)}
            if vehicle is not None
            else {}
        )
        return KitInstance.objects.get(
            pk=add_kit_instance(
                label=label,
                definition_id=self.definition,
                **placement,
                **self.context(self.supervisor),
            ).body["kit_id"]
        )

    def assert_refused(self, response):
        self.assertContains(response, "already used for a different change", status_code=409)
        self.assertContains(response, "Nothing was changed.", status_code=409)

    def test_assigning_a_second_kit_with_the_same_operation_id_is_refused(self):
        first, second = self.kit("Synthetic kit A"), self.kit("Synthetic kit B")
        operation = str(uuid.uuid4())
        fields = {"stage": "assign", "compartment_id": str(self.cabinet.pk)}
        saved = self.post(
            self.client_, self.url, kit_id=str(first.pk), operation_id=operation, **fields
        )
        self.assertEqual(saved.status_code, 302)

        reused = self.post(
            self.client_, self.url, kit_id=str(second.pk), operation_id=operation, **fields
        )

        self.assert_refused(reused)
        second.refresh_from_db()
        self.assertIsNone(second.vehicle_id)
        self.assertEqual(KitAssignmentEvent.objects.filter(kit=second).count(), 1)
        # An exact resubmission is still an ordinary replay of the saved assignment.
        again = self.post(
            self.client_, self.url, kit_id=str(first.pk), operation_id=operation, **fields
        )
        self.assertEqual(again.status_code, 302)
        self.assertEqual(KitAssignmentEvent.objects.filter(kit=first).count(), 2)

    def test_returning_a_second_kit_with_the_same_operation_id_is_refused(self):
        first = self.kit("Synthetic kit A", self.vehicle)
        second = self.kit("Synthetic kit B", self.vehicle)
        operation = str(uuid.uuid4())
        saved = self.post(
            self.client_, self.url, stage="stock", kit_id=str(first.pk), operation_id=operation
        )
        self.assertEqual(saved.status_code, 302)

        reused = self.post(
            self.client_, self.url, stage="stock", kit_id=str(second.pk), operation_id=operation
        )

        self.assert_refused(reused)
        second.refresh_from_db()
        self.assertEqual(second.vehicle_id, self.vehicle.pk)
        self.assertEqual(KitAssignmentEvent.objects.filter(kit=second).count(), 1)

    def test_creating_a_second_kit_with_the_same_operation_id_is_refused(self):
        operation = str(uuid.uuid4())
        fields = {"stage": "create", "definition_id": self.definition, "operation_id": operation}
        saved = self.post(self.client_, self.inventory_url, label="Synthetic kit A", **fields)
        self.assertEqual(saved.status_code, 302)

        reused = self.post(self.client_, self.inventory_url, label="Synthetic kit B", **fields)

        self.assert_refused(reused)
        self.assertContains(reused, 'value="Synthetic kit B"', status_code=409)
        self.assertFalse(KitInstance.objects.filter(label="Synthetic kit B").exists())
        self.assertEqual(KitInstance.objects.filter(label="Synthetic kit A").count(), 1)

    def test_a_kit_definition_form_reused_for_another_definition_is_refused(self):
        # The kit definition pages share the checklist template pages' command helper.
        supervisor, _ = self.harness.sign_in("supervisor")
        url = "/administration/kit-definitions/"
        operation = str(uuid.uuid4())
        saved = self.post(
            supervisor, url, stage="create", label="Synthetic kit one", operation_id=operation
        )
        self.assertEqual(saved.status_code, 302)

        reused = self.post(
            supervisor, url, stage="create", label="Synthetic kit two", operation_id=operation
        )

        self.assert_refused(reused)
        self.assertFalse(KitDefinition.objects.filter(label="Synthetic kit two").exists())

    def test_another_users_operation_id_is_refused_without_saying_why(self):
        # PR #298 review: OperationConflict is a ValueError. Each page must catch it before its
        # broad ValueError handler, or the page shows a 400 naming OPERATION_CONFLICT.
        supervisor, _ = self.harness.sign_in("supervisor")
        stocked, placed = self.kit("Synthetic kit B"), self.kit("Synthetic kit C", self.vehicle)
        operation = str(uuid.uuid4())
        saved = self.post(
            self.client_,
            self.url,
            stage="assign",
            kit_id=str(self.kit("Synthetic kit A").pk),
            compartment_id=str(self.cabinet.pk),
            operation_id=operation,
        )
        self.assertEqual(saved.status_code, 302)
        attempts = {
            "assign": (
                self.url,
                {
                    "stage": "assign",
                    "kit_id": str(stocked.pk),
                    "compartment_id": str(self.cabinet.pk),
                },
            ),
            "stock": (self.url, {"stage": "stock", "kit_id": str(placed.pk)}),
            "create": (
                self.inventory_url,
                {"stage": "create", "definition_id": self.definition, "label": "Synthetic kit D"},
            ),
            "definition": (
                "/administration/kit-definitions/",
                {"stage": "create", "label": "Synthetic kit two"},
            ),
        }
        for name, (url, fields) in attempts.items():
            with self.subTest(page=name):
                reused = self.post(supervisor, url, operation_id=operation, **fields)
                self.assert_refused(reused)
                self.assertNotContains(reused, "OPERATION_CONFLICT", status_code=409)
        stocked.refresh_from_db()
        placed.refresh_from_db()
        self.assertIsNone(stocked.vehicle_id)
        self.assertEqual(placed.vehicle_id, self.vehicle.pk)
        self.assertFalse(KitInstance.objects.filter(label="Synthetic kit D").exists())
        self.assertFalse(KitDefinition.objects.filter(label="Synthetic kit two").exists())


@override_settings(**real_collaborator_settings())
class AdministrationLandingTests(KitAdminCase):
    def links(self, sub):
        client, _ = self.harness.sign_in(sub)
        html = client.get("/administration/").content.decode()
        return set(re.findall(r'<li><a href="(/administration/[^"]+)"', html))

    def test_each_role_sees_only_the_pages_it_may_open(self):
        self.assertEqual(self.links("officer"), {"/administration/kit-instances/locations/"})
        self.assertNotIn("/administration/kit-instances/locations/", self.links("crew"))
        supervisor = self.links("supervisor")
        self.assertIn("/administration/vehicles/", supervisor)
        self.assertIn("/administration/kit-instances/locations/", supervisor)
        # One vehicle's settings are on that vehicle's page (issue #894).
        for path in ("kit-lists", "positions", "vehicle-files", "kit-instances/vehicles"):
            self.assertNotIn(f"/administration/{path}/", supervisor)
        self.assertNotIn("/administration/roles/", supervisor)
        self.assertIn("/administration/roles/", self.links("admin"))
