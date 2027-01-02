"""Compartments and systems screens over HTTP (SPEC 4.8 CFG-2, CFG-6; issue #130 part 5b)."""

import re
import uuid

from django.test import override_settings

from cya.checklists.models import Compartment
from cya.core.models import AuditEvent
from cya.kits import positions
from cya.kits.models import PositionKey, VehiclePositionKey
from cya.kits.positions import add_position
from cya.kits.tests.support import KitCase
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

LIST = "/administration/positions/"


@override_settings(**real_collaborator_settings())
class PositionPagesTests(KitCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)
        self.client_, _ = self.harness.sign_in("supervisor")
        self.url = f"{LIST}{self.vehicle.pk}/"

    def csrf(self, client=None):
        page = (client or self.client_).get(self.url)
        return re.search(
            r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()
        ).group(1)

    def post(self, client=None, **fields):
        client = client or self.client_
        fields.setdefault("operation_id", str(uuid.uuid4()))
        return client.post(self.url, {"csrfmiddlewaretoken": self.csrf(client), **fields})

    def rows(self, slot=None):
        return list(
            Compartment.objects.filter(
                vehicle=self.vehicle, stable_slot_id=slot or self.cabinet.stable_slot_id
            )
            .order_by("revision")
            .values_list("revision", "label", "display_order", "retired")
        )

    def test_crew_and_supply_officers_are_refused_and_audited(self):
        for sub in ("crew", "officer"):
            client, user = self.harness.sign_in(sub)
            with self.subTest(role=sub):
                self.assertEqual(client.get(LIST).status_code, 403)
                self.assertEqual(client.get(self.url).status_code, 403)
                self.assertTrue(
                    AuditEvent.objects.filter(actor_user=user, outcome="DENIED").exists()
                )

    def test_supervisors_reach_positions_from_administration_but_not_roles(self):
        landing = self.client_.get("/administration/")
        self.assertEqual(landing.status_code, 200)
        self.assertContains(landing, 'href="/administration/vehicles/"')
        self.assertNotContains(landing, 'href="/administration/roles/"')
        self.assertEqual(self.client_.get("/administration/roles/").status_code, 403)
        # The old chooser's address leads to the list of vehicles (issue #894).
        self.assertRedirects(self.client_.get(LIST), "/administration/vehicles/")
        listing = self.client_.get("/administration/vehicles/")
        self.assertContains(listing, f'href="{self.url}"')
        page = self.client_.get(self.url)
        self.assertContains(page, self.cabinet.label)
        self.assertContains(page, 'name="stage" value="add"')
        # Issue #176: the add and rename/reorder fields use the full-size admin field style.
        self.assertContains(page, 'aria-labelledby="add-heading" class="admin-form"')
        self.assertGreaterEqual(
            page.content.decode().count('class="admin-form">'), 2
        )  # add + a row
        admin, _ = self.harness.sign_in("admin")
        self.assertContains(admin.get("/administration/"), 'href="/administration/roles/"')

    def test_an_unknown_vehicle_is_not_found(self):
        self.assertEqual(self.client_.get(f"{LIST}{uuid.uuid4()}/").status_code, 404)

    def test_add_then_a_resubmitted_form_replays_instead_of_adding_twice(self):
        operation = str(uuid.uuid4())
        fields = {
            "stage": "add",
            "kind": "COMPARTMENT",
            "label": "Synthetic drawer",
            "key": "drawer",
            "display_order": "3",
            "operation_id": operation,
        }
        first = self.post(**fields)
        self.assertEqual(first.status_code, 302)
        self.assertIn("saved=add", first["Location"])
        slot = PositionKey.objects.get(key="drawer").stable_slot_id
        self.assertEqual(self.rows(slot), [(1, "Synthetic drawer", 3, False)])
        self.assertEqual(self.post(**fields).status_code, 302)
        self.assertEqual(len(self.rows(slot)), 1)
        self.assertContains(self.client_.get(first["Location"]), "Compartment or system added.")

    def test_a_form_reused_for_a_different_position_is_refused(self):
        # Issue #297: run_command replays the first add and applies nothing; that is not a save.
        operation = str(uuid.uuid4())
        fields = {"stage": "add", "kind": "COMPARTMENT", "display_order": "3"}
        first = self.post(label="Synthetic drawer", key="drawer", operation_id=operation, **fields)
        self.assertEqual(first.status_code, 302)

        reused = self.post(label="Synthetic shelf", key="shelf", operation_id=operation, **fields)

        self.assertContains(reused, "already used for a different change", status_code=409)
        self.assertContains(reused, "Nothing was changed.", status_code=409)
        self.assertFalse(PositionKey.objects.filter(key="shelf").exists())

    def test_another_users_operation_id_is_refused_without_saying_why(self):
        # PR #298 review: the conflict is a ValueError and must not fall into the 400 handler.
        operation = str(uuid.uuid4())
        fields = {"stage": "add", "kind": "COMPARTMENT", "display_order": "3"}
        first = self.post(label="Synthetic drawer", key="drawer", operation_id=operation, **fields)
        self.assertEqual(first.status_code, 302)
        admin, _ = self.harness.sign_in("admin")

        reused = self.post(
            admin, label="Synthetic shelf", key="shelf", operation_id=operation, **fields
        )

        self.assertContains(reused, "already used for a different change", status_code=409)
        self.assertContains(reused, "Nothing was changed.", status_code=409)
        self.assertNotContains(reused, "OPERATION_CONFLICT", status_code=409)
        self.assertFalse(PositionKey.objects.filter(key="shelf").exists())

    def test_the_page_explains_each_kind_and_what_a_key_is_for(self):
        # Issue #238 F1, F1a, F1b, F1c.
        page = self.client_.get(self.url)
        self.assertContains(page, "Driver-side exterior compartment 1")
        self.assertContains(page, "Lights and sirens")
        self.assertContains(page, '<fieldset aria-describedby="add-kind-help">')
        self.assertContains(page, "Add a compartment or system")
        self.assertNotContains(page, "Add a position")
        self.assertContains(page, "the vehicle can't be exported until")
        # Before the cutover a key is still shared between vehicles (pre-5.0.0 behaviour).
        self.assertContains(page, "already used on another vehicle")
        self.assertContains(page, "An Administrator can set a missing key.")
        self.record_cutover()
        page = self.client_.get(self.url)
        self.assertNotContains(page, "already used on another vehicle")
        self.assertContains(page, "the same key on another vehicle names an unrelated place")
        self.assertContains(page, "An Administrator can set a missing key on this page.")
        self.assertNotContains(page, 'value="set-key"')

    def test_alphabetize_preview_is_read_only_and_shows_current_and_proposed_orders(self):
        add_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            label="Interior 10",
            key="interior-ten",
            **self.context(),
        )
        add_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            label="Interior 2",
            key="interior-two",
            **self.context(),
        )
        before = Compartment.objects.filter(vehicle=self.vehicle).count()
        response = self.post(stage="alphabetize-preview")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Preview alphabetize positions")
        self.assertContains(response, "Current order")
        self.assertContains(response, "Proposed order")
        self.assertContains(response, "Interior 2")
        self.assertContains(response, "Interior 10")
        self.assertContains(response, 'name="stage" value="alphabetize"')
        self.assertRegex(response.content.decode(), r'name="layout_digest" value="[0-9a-f]{64}"')
        self.assertEqual(Compartment.objects.filter(vehicle=self.vehicle).count(), before)

    def test_alphabetize_confirmation_is_audited_and_stale_preview_is_refused(self):
        add_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            label="Zulu",
            key="alphabet-zulu",
            display_order=1,
            **self.context(),
        )
        add_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            label="Alpha",
            key="alphabet-alpha",
            display_order=2,
            **self.context(),
        )
        preview = self.post(stage="alphabetize-preview")
        digest = re.search(
            r'name="layout_digest" value="([0-9a-f]{64})"', preview.content.decode()
        ).group(1)
        before = Compartment.objects.filter(vehicle=self.vehicle).count()
        operation = str(uuid.uuid4())
        saved = self.post(stage="alphabetize", layout_digest=digest, operation_id=operation)
        self.assertEqual(saved.status_code, 302)
        self.assertIn("saved=alphabetize", saved["Location"])
        self.assertEqual(Compartment.objects.filter(vehicle=self.vehicle).count(), before + 3)
        audit = AuditEvent.objects.filter(action="POSITION_ALPHABETIZE", outcome="SUCCEEDED")
        self.assertTrue(audit.exists())
        self.assertContains(self.client_.get(saved["Location"]), "Positions alphabetized")
        current = [
            row
            for row, _key in positions.positions(
                str(self.org.pk), str(self.vehicle.pk), "COMPARTMENT"
            )
        ]
        self.assertEqual([row.display_order for row in current if not row.retired], [1, 2, 3])

        stale = self.post(stage="alphabetize-preview")
        stale_digest = re.search(
            r'name="layout_digest" value="([0-9a-f]{64})"', stale.content.decode()
        ).group(1)
        add_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            label="Concurrent",
            key="concurrent",
            **self.context(),
        )
        count = Compartment.objects.filter(vehicle=self.vehicle).count()
        refused = self.post(stage="alphabetize", layout_digest=stale_digest)
        self.assertContains(refused, "vehicle layout changed", status_code=409)
        self.assertEqual(Compartment.objects.filter(vehicle=self.vehicle).count(), count)

    def test_an_administrator_sets_a_missing_key_once_after_the_cutover(self):
        self.record_cutover()
        admin_client, _ = self.harness.sign_in("admin")
        page = admin_client.get(self.url)
        self.assertContains(page, "You can set a missing key under Edit.")
        self.assertContains(page, 'value="set-key"')
        self.assertContains(page, f'<label for="key-{self.slot}">Key for')

        response = self.post(
            admin_client, stage="set-key", kind="COMPARTMENT", slot=self.slot, key="cabinet-a"
        )

        self.assertEqual(response.status_code, 302)
        self.assertContains(admin_client.get(response["Location"]), "Key set.")
        key = VehiclePositionKey.objects.get(vehicle=self.vehicle, stable_slot_id=self.slot)
        self.assertEqual(key.key, "cabinet-a")
        again = self.post(
            admin_client, stage="set-key", kind="COMPARTMENT", slot=self.slot, key="other"
        )
        self.assertEqual(again.status_code, 400)
        self.assertContains(again, "never changes", status_code=400)

    def test_a_supervisor_cannot_set_a_key(self):
        self.record_cutover()
        response = self.post(stage="set-key", kind="COMPARTMENT", slot=self.slot, key="cabinet-a")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(VehiclePositionKey.objects.filter(vehicle=self.vehicle).exists())

    def test_bad_input_is_shown_with_the_form_kept(self):
        response = self.post(
            stage="add",
            kind="COMPARTMENT",
            label="Synthetic drawer",
            key="Not A Key",
            display_order="",
        )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Nothing was changed.", status_code=400)
        self.assertContains(response, 'value="Not A Key"', status_code=400)
        response = self.post(
            stage="add",
            kind="COMPARTMENT",
            label="Synthetic drawer",
            key="drawer",
            display_order="two",
        )
        self.assertContains(response, "order must be a whole number", status_code=400)
        self.assertFalse(PositionKey.objects.filter(key="drawer").exists())
        self.assertEqual(self.post(stage="unknown").status_code, 400)
        self.assertEqual(self.post(stage="add", operation_id="not-a-uuid").status_code, 400)
        # Only an exact canonical UUID v4 is accepted; a v1 or non-canonical form is refused
        # rather than rewritten into some other idempotency key (PR #170 review).
        for other in (
            "6ba7b810-9dad-11d1-80b4-00c04fd430c8",  # version 1
            str(uuid.uuid4()).upper(),
            "{" + str(uuid.uuid4()) + "}",
        ):
            with self.subTest(operation_id=other):
                response = self.post(
                    stage="add",
                    kind="COMPARTMENT",
                    label="Synthetic drawer",
                    key="drawer",
                    display_order="",
                    operation_id=other,
                )
                self.assertEqual(response.status_code, 400)
        self.assertFalse(PositionKey.objects.filter(key="drawer").exists())

    def test_rename_and_reorder_append_a_revision(self):
        slot = str(self.cabinet.stable_slot_id)
        response = self.post(
            stage="revise",
            kind="COMPARTMENT",
            slot=slot,
            label="Renamed cabinet",
            display_order="2",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.rows()[-1], (2, "Renamed cabinet", 2, False))
        unchanged = self.post(
            stage="revise",
            kind="COMPARTMENT",
            slot=slot,
            label="Renamed cabinet",
            display_order="2",
        )
        self.assertContains(unchanged, "already has those values", status_code=400)

    def test_retiring_shows_blockers_or_asks_to_confirm(self):
        self.publish_schedule("test-0600")
        self.published_version()
        self.bind()
        slot = str(self.cabinet.stable_slot_id)
        blocked = self.post(stage="retire-preview", kind="COMPARTMENT", slot=slot)
        self.assertEqual(blocked.status_code, 200)
        self.assertContains(blocked, "cannot be retired")
        self.assertNotContains(blocked, 'name="stage" value="retire"')
        self.bind(action="UNBIND")
        preview = self.post(stage="retire-preview", kind="COMPARTMENT", slot=slot)
        self.assertContains(preview, 'name="stage" value="retire"')
        operation = re.search(
            r'name="stage" value="retire">.*?name="operation_id" value="([^"]+)"',
            preview.content.decode(),
            re.S,
        ).group(1)
        done = self.post(stage="retire", kind="COMPARTMENT", slot=slot, operation_id=operation)
        self.assertEqual(done.status_code, 302)
        self.assertTrue(self.rows()[-1][3], "retired")
        page = self.client_.get(self.url)
        self.assertNotContains(page, f'aria-label="Retire {self.cabinet.label}"')

    def add(self, label, vehicle=None, kind="COMPARTMENT"):
        return add_position(
            vehicle_id=str((vehicle or self.vehicle).pk),
            kind=kind,
            label=label,
            key=label.lower().replace(" ", "-"),
            **self.context(),
        ).body["stable_slot_id"]

    def in_use(self, vehicle=None):
        found = positions.positions(
            str(self.org.pk), str((vehicle or self.vehicle).pk), "COMPARTMENT"
        )
        return [str(row.stable_slot_id) for row, _key in found if not row.retired]

    def reorder(self, order, digest=None, **fields):
        digest = (
            digest
            or positions.alphabetize_preview(
                vehicle_id=str(self.vehicle.pk), organization_id=str(self.org.pk)
            )["layout_digest"]
        )
        return self.post(
            stage="reorder", kind="COMPARTMENT", order=order, layout_digest=digest, **fields
        )

    def test_an_arranged_order_is_saved_and_leaves_the_other_vehicle_alone(self):
        self.add("Shelf 10")
        self.add("Shelf 2")
        other = self.in_use(self.vehicle_b)
        page = self.client_.get(self.url).content.decode()
        listed = re.findall(r'name="order" value="([^"]+)" form="reorder-compartment"', page)
        self.assertEqual(listed, self.in_use())
        self.assertLess(page.index("Shelf 2"), page.index("Shelf 10"), "natural order by default")

        wanted = listed[::-1]
        saved = self.reorder(wanted)
        self.assertIn("saved=reorder", saved["Location"])
        self.assertEqual(self.in_use(), wanted)
        self.assertEqual(self.in_use(self.vehicle_b), other)
        self.assertContains(self.client_.get(saved["Location"]), "Order saved")
        self.assertIn("saved=reorder-unchanged", self.reorder(wanted)["Location"])

    def test_an_order_from_an_old_page_is_refused_and_the_current_one_shown(self):
        before = self.in_use()
        digest = positions.alphabetize_preview(
            vehicle_id=str(self.vehicle.pk), organization_id=str(self.org.pk)
        )["layout_digest"]
        self.add("Concurrent")
        refused = self.reorder(before, digest=digest)
        self.assertContains(refused, "changed since the page loaded", status_code=409)
        self.assertContains(refused, "Concurrent", status_code=409)

    def test_a_row_shows_its_settings_and_edits_on_demand(self):
        page = self.client_.get(self.url).content.decode()
        row = re.search(rf'<li class="position-row" data-slot="{self.slot}".*?</li>', page, re.S)
        row = row.group(0)
        self.assertIn('<details class="row-edit">', row)
        self.assertIn(f'aria-label="Move up {self.cabinet.label}"', row)
        self.assertIn("Not sealable", row)
        # A refused edit opens its own row again with what was typed.
        refused = self.post(
            stage="revise", kind="COMPARTMENT", slot=self.slot, label="Typed", display_order="two"
        )
        self.assertContains(refused, '<details class="row-edit" open>', count=1, status_code=400)
        self.assertContains(refused, 'value="Typed"', status_code=400)

    def test_the_tabs_keep_the_vehicle(self):
        page = self.client_.get(self.url).content.decode()
        tabs = re.search(r'<nav class="vehicle-tabs".*?</nav>', page, re.S).group(0)
        pk = self.vehicle.pk
        self.assertEqual(
            re.findall(r'href="([^"]+)"', tabs),
            [
                f"/administration/vehicles/{pk}/",
                self.url,
                f"/administration/kit-instances/{pk}/",
                f"/administration/vehicles/{pk}/bindings/",
                f"/administration/vehicle-files/?vehicle={pk}",
            ],
        )
        self.assertEqual(tabs.count("aria-current"), 1)
