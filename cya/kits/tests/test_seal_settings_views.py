"""The sealable setting on the vehicle configuration pages (SPEC 10.1 SEAL-1, 10.2 CAB-1; #882)."""

import html
import re
import uuid
from unittest import mock

from django.db import OperationalError
from django.test import override_settings

from cya.checklists.models import Compartment
from cya.core.models import AuditEvent
from cya.kits.commands import add_kit_instance
from cya.kits.models import KitSealDesignation
from cya.kits.positions import revise_position
from cya.kits.seal_settings import STATES
from cya.kits.sealable import designate_compartment_sealable, designate_kit_sealable
from cya.kits.tests.test_kit_admin_views import KitAdminCase
from cya.seals.tests.audit_support import append_synthetic_reseal
from cya.testing.role_http import real_collaborator_settings


def text(response):
    """The page's words; hidden name parts start with a no-break space, read here as a space."""
    words = html.unescape(re.sub(r"<[^>]+>", " ", response.content.decode()))
    return re.sub(r"\s+", " ", words)


class SealSettingCase(KitAdminCase):
    def setUp(self):
        super().setUp()
        self.supervisor_, _ = self.harness.sign_in("supervisor")
        self.cabinet_ = self.compartment_of(self.vehicle)
        self.positions = f"/administration/positions/{self.vehicle.pk}/"
        self.kits_url = f"/administration/kit-instances/{self.vehicle.pk}/"

    def kit(self, label="Synthetic kit"):
        return add_kit_instance(
            label=label,
            vehicle_id=str(self.vehicle.pk),
            compartment_id=str(self.cabinet_.pk),
            definition_id=self.definition,
            **self.context(self.supervisor),
        ).body["kit_id"]

    def revisions(self):
        return list(
            Compartment.objects.filter(
                vehicle=self.vehicle, stable_slot_id=self.cabinet_.stable_slot_id
            )
            .order_by("revision")
            .values_list("sealable", flat=True)
        )

    def designations(self, kit_id):
        return list(
            KitSealDesignation.objects.filter(kit_id=kit_id)
            .order_by("sequence")
            .values_list("sealable", flat=True)
        )


@override_settings(**real_collaborator_settings())
class CompartmentSettingTests(SealSettingCase):
    def set(self, sealable, client=None, **fields):
        fields.setdefault("compartment_id", str(self.cabinet_.pk))
        return self.post(
            client or self.supervisor_,
            self.positions,
            stage="sealable",
            sealable=sealable,
            **fields,
        )

    def test_turning_it_on_and_off_keeps_the_history(self):
        label = self.cabinet_.label
        self.assertIn(f"Make {label} sealable", text(self.supervisor_.get(self.positions)))

        on = self.set("true")
        self.assertEqual(on.status_code, 302)
        self.assertIn("saved=sealable-on", on["Location"])
        page = text(self.supervisor_.get(on["Location"]))
        self.assertIn("It counts as open until someone inspects it in full and seals it.", page)
        self.assertIn(STATES["OPEN"], page)
        self.assertIn(f"Make {label} not sealable", page)

        off = self.set("false")
        self.assertIn("saved=sealable-off", off["Location"])
        self.assertEqual(self.revisions(), [False, True, False])
        self.assertNotIn(STATES["OPEN"], text(self.supervisor_.get(self.positions)))

    def test_the_seals_state_is_shown_apart_from_the_setting(self):
        self.set("true")
        append_synthetic_reseal(
            self.org, self.supervisor, self.vehicle, slot_id=str(self.cabinet_.stable_slot_id)
        )
        self.assertIn("Sealed · no expiration", text(self.supervisor_.get(self.positions)))
        # CAB-7: a seal made under an earlier designation is not relied on.
        self.set("false")
        self.set("true")
        self.assertIn(STATES["RESEAL_REQUIRED"], text(self.supervisor_.get(self.positions)))

    def test_a_resubmitted_form_replays_and_a_repeated_change_is_refused(self):
        operation = str(uuid.uuid4())
        self.assertEqual(self.set("true", operation_id=operation).status_code, 302)
        self.assertEqual(self.set("true", operation_id=operation).status_code, 302)
        self.assertEqual(self.revisions(), [False, True])
        again = self.set("true")
        self.assertContains(again, "already has that designation", status_code=400)
        self.assertEqual(self.revisions(), [False, True])

    def test_malformed_settings_change_nothing(self):
        for sealable in ("", "yes", "True"):
            with self.subTest(sealable):
                self.assertEqual(self.set(sealable).status_code, 400)
        for compartment in ("", "nope", str(uuid.uuid4())):
            with self.subTest(compartment):
                self.assertEqual(self.set("true", compartment_id=compartment).status_code, 400)
        self.assertEqual(self.revisions(), [False])

    def test_crew_and_supply_officers_are_refused_and_audited(self):
        token_page = self.supervisor_.get(self.positions)
        self.assertEqual(token_page.status_code, 200)
        for role in ("crew", "officer"):
            client, user = self.harness.sign_in(role)
            with self.subTest(role):
                self.assertEqual(client.get(self.positions).status_code, 403)
                self.assertTrue(
                    AuditEvent.objects.filter(actor_user=user, outcome="DENIED").exists()
                )
        self.assertEqual(self.revisions(), [False])

    def test_a_retired_compartment_and_a_system_have_no_control(self):
        revise_position(
            vehicle_id=str(self.vehicle.pk),
            kind="COMPARTMENT",
            stable_slot_id=str(self.cabinet_.stable_slot_id),
            retired=True,
            **self.context(self.supervisor),
        )
        page = text(self.supervisor_.get(self.positions))
        self.assertNotIn(f"Make {self.cabinet_.label} sealable", page)
        self.assertEqual(self.set("true").status_code, 400)

    def test_an_unreadable_state_is_never_shown_as_open(self):
        self.set("true")
        with (
            self.assertLogs("cya.kits.seal_settings", "ERROR"),
            mock.patch("cya.seals.readers.subjects", side_effect=OperationalError("synthetic")),
        ):
            page = text(self.supervisor_.get(self.positions))
        self.assertIn("Seal state unavailable", page)
        self.assertNotIn(STATES["OPEN"], page)


@override_settings(**real_collaborator_settings())
class KitSettingTests(SealSettingCase):
    def set(self, kit_id, sealable, client=None, **fields):
        return self.post(
            client or self.supervisor_,
            self.kits_url,
            stage="sealable",
            kit_id=kit_id,
            sealable=sealable,
            **fields,
        )

    def test_the_setting_belongs_to_one_physical_kit(self):
        first, second = self.kit("Synthetic kit A"), self.kit("Synthetic kit B")
        response = self.set(first, "true")
        self.assertIn("saved=sealable-on", response["Location"])
        page = text(self.supervisor_.get(response["Location"]))
        self.assertIn("Make Synthetic kit A not sealable", page)
        self.assertIn("Make Synthetic kit B sealable", page)
        self.assertEqual(page.count(STATES["OPEN"]), 1)
        self.assertEqual((self.designations(first), self.designations(second)), ([True], []))

        self.set(first, "false")
        self.assertEqual(self.designations(first), [True, False])

    def test_the_seals_state_is_shown_apart_from_the_setting(self):
        kit = self.kit()
        designate_kit_sealable(kit_id=kit, sealable=True, **self.context(self.supervisor))
        append_synthetic_reseal(self.org, self.supervisor, self.vehicle, kit_id=kit)
        self.assertIn("Sealed · no expiration", text(self.supervisor_.get(self.kits_url)))

    def test_a_supply_officer_sees_the_setting_but_cannot_change_it(self):
        kit = self.kit()
        designate_kit_sealable(kit_id=kit, sealable=True, **self.context(self.supervisor))
        client, user = self.harness.sign_in("officer")
        page = text(client.get(self.kits_url))
        self.assertIn(STATES["OPEN"], page)
        self.assertIn("A Supervisor or an Administrator can change it.", page)
        self.assertNotIn("Make Synthetic kit not sealable", page)
        self.assertEqual(self.set(kit, "false", client).status_code, 403)
        self.assertEqual(self.designations(kit), [True])
        self.assertTrue(AuditEvent.objects.filter(actor_user=user, outcome="DENIED").exists())

    def test_malformed_repeated_and_unknown_kits_change_nothing(self):
        kit = self.kit()
        for kit_id, sealable in (
            (kit, ""),
            (kit, "1"),
            ("nope", "true"),
            (str(uuid.uuid4()), "true"),
        ):
            with self.subTest(kit_id=kit_id, sealable=sealable):
                self.assertEqual(self.set(kit_id, sealable).status_code, 400)
        self.assertEqual(self.set(kit, "false").status_code, 400)
        self.assertEqual(self.designations(kit), [])
        operation = str(uuid.uuid4())
        for _ in range(2):
            self.assertEqual(self.set(kit, "true", operation_id=operation).status_code, 302)
        self.assertEqual(self.designations(kit), [True])

    def test_a_scheduled_or_later_cabinet_change_does_not_touch_the_kit(self):
        kit = self.kit()
        self.set(kit, "true")
        designate_compartment_sealable(
            vehicle_id=str(self.vehicle.pk),
            compartment_id=str(self.cabinet_.pk),
            sealable=True,
            **self.context(self.supervisor),
        )
        self.assertEqual(self.designations(kit), [True])
