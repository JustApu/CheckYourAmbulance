"""Crew seal views show current requirements without prefilling observations."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from cya.seals.readers import inspection_scope, subjects
from cya.seals.scope import ScopeItem


class SealReaderTests(SimpleTestCase):
    def kit_row(self, designated_after_seal=False):
        now = datetime(2026, 11, 14, tzinfo=UTC)
        sealed_at = now - timedelta(days=2)
        start = sealed_at + timedelta(hours=1) if designated_after_seal else sealed_at
        vehicle = SimpleNamespace(pk="vehicle", organization=SimpleNamespace(station_zone="UTC"))
        kit = SimpleNamespace(
            pk="kit", vehicle_id="vehicle", label="Sample kit", compartment_id=None
        )
        event = SimpleNamespace(
            pk="event",
            kit_id="kit",
            event_type="RESEAL",
            expiration=now.date(),
            no_expiration=False,
            recorded_at=sealed_at,
            performed_at=None,
        )
        with (
            patch("cya.seals.readers._vehicle", return_value=vehicle),
            patch("cya.seals.readers._bounded", side_effect=[[], [kit], [event]]),
            patch("cya.seals.readers.Compartment.objects"),
            patch("cya.seals.readers.KitInstance.objects"),
            patch("cya.seals.readers.SealEvent.objects"),
            patch("cya.seals.readers.kit_sealable", return_value={"kit": True}),
            patch("cya.seals.readers.kit_designation_starts", return_value={"kit": start}),
            patch("cya.seals.readers.compartment_designation_starts", return_value={}),
        ):
            return subjects("org", "vehicle", at=now)[0]

    def test_subjects_show_expiry_and_latest_tip(self):
        row = self.kit_row()
        self.assertEqual(
            (row["state"], row["tip_id"], row["expiration"]), ("SEALED", "event", "2026-11-14")
        )
        self.assertNotIn("marking", row)

    def test_a_seal_from_before_the_current_designation_needs_a_reseal(self):
        # SEAL-10 (issue #608 review): designation off and on again; the old seal is not relied
        # on, so the page asks for a break and a full inspection.
        self.assertEqual(self.kit_row(designated_after_seal=True)["state"], "RESEAL_REQUIRED")

    def test_a_cabinet_carries_every_revision_a_checklist_row_may_name(self):
        # Issue #882: a session's rows keep the revision their checklist was published with.
        now = datetime(2026, 11, 14, tzinfo=UTC)
        vehicle = SimpleNamespace(pk="vehicle", organization=SimpleNamespace(station_zone="UTC"))
        revisions = [
            SimpleNamespace(
                pk=pk,
                vehicle_id="vehicle",
                stable_slot_id=slot,
                label=slot,
                sealable=sealable,
                retired=False,
            )
            for pk, slot, sealable in (
                ("new", "cabinet", True),
                ("old", "cabinet", False),
                ("other", "shelf", False),
            )
        ]
        with (
            patch("cya.seals.readers._vehicle", return_value=vehicle),
            patch("cya.seals.readers._bounded", side_effect=[revisions, [], []]),
            patch("cya.seals.readers.Compartment.objects"),
            patch("cya.seals.readers.KitInstance.objects"),
            patch("cya.seals.readers.SealEvent.objects"),
            patch("cya.seals.readers.compartment_designation_starts", return_value={}),
        ):
            rows = subjects("org", "vehicle", at=now)
        self.assertEqual(
            [(r["id"], r["state"], r["compartment_ids"]) for r in rows],
            [("cabinet", "OPEN", ["new", "old"])],
        )
        self.assertNotIn("compartment_ids", self.kit_row())

    def test_inspection_scope_never_includes_previous_counts_or_dates(self):
        item = ScopeItem(
            "item", None, "definition", "TEMPLATE", "QUANTITY", 2, None, True, ("PASSED", "FAILED")
        )
        subject = {"kind": "slot", "id": "slot", "label": "Sample"}
        with (
            patch("cya.seals.readers._vehicle"),
            patch("cya.seals.readers.subjects", return_value=[subject]),
            patch("cya.seals.readers.resolve_scope", return_value=((item,), {})),
            patch("cya.seals.readers.resolve_kit_lines", return_value=()),
            patch("cya.seals.readers.resolve_kit_presence", return_value=()),
            patch("cya.seals.readers.Item.objects") as items,
            patch("cya.seals.readers.KitInstance.objects") as kits,
            patch("cya.seals.readers.KitDefinition.objects") as definitions,
        ):
            items.filter.return_value.values_list.side_effect = [[("item", "Sample item")], []]
            kits.filter.return_value.values_list.return_value = []
            definitions.filter.return_value = []
            data = inspection_scope(
                "org", "vehicle", "slot", "slot", at=datetime(2026, 11, 14, tzinfo=UTC)
            )
        self.assertTrue(data["items"][0]["expiration_tracked"])
        self.assertNotIn("count", data["items"][0])
        self.assertNotIn("expiration", data["items"][0])
