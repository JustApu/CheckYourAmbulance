"""AC-74, equipment checklists and templates, as a scenario (issue #845)."""

from datetime import timedelta
from uuid import uuid4

from cya.checks.commands import CheckError
from cya.checks.models import CheckRecord
from cya.deficiencies.models import Deficiency
from cya.equipment_maintenance import check_templates
from cya.equipment_maintenance.models import (
    EquipmentChecklistDraft,
)
from cya.maintenance.models import MaintenanceRule
from cya.maintenance.tests.equipment_scenarios.base import (
    EquipmentScenario,
    condition,
    count,
    expiration,
    measurement,
)
from cya.odometer.models import EngineHoursEntry, OdometerEntry

BOAT = [
    condition("Hull"),
    count("Life jackets", 6, "jackets"),
    measurement("Fuel", "litres", minimum="20"),
    expiration("Flares"),
    measurement("Engine hours", "hours"),
]
SUCTION = [
    condition("Case"),
    measurement("Vacuum", "mmHg", minimum="300"),
    count("Canisters", 2, "canisters"),
]


class ChecklistScenario(EquipmentScenario):
    # Setup ----------------------------------------------------------------------------------------

    def equipment_agency_with_boat_monitor_and_suction_units(self):
        self.boat = self.new_asset("BOAT-1", "Rescue boat 1")
        self.monitor_3 = self.new_asset("MONITOR-3", "Cardiac monitor 3")
        self.units = [self.new_asset(f"SUCTION-{n}", f"Suction unit {n}") for n in range(1, 5)]

    def boat_checklist_with_each_item_kind(self):
        self.boat_pins = self.set_up_on_page(self.boat, BOAT, self.supervisor)

    def suction_unit_template(self):
        saved = self.run_as(
            self.admin,
            check_templates.save_template,
            name="Portable suction unit",
            items=SUCTION,
            schedule=None,
        ).body
        self.template_id = saved["template_id"]

    # Actions --------------------------------------------------------------------------------------

    def outcome(self, name, **values):
        """The outcome that the value gives, with a new problem for it where it is Failed."""
        for problem in ({}, {"deficiency": self.new_problem()}):
            try:
                made = self.record(self.boat_pins[name], **values, **problem)
            except CheckError as error:
                if problem:
                    raise
                self.assertEqual(error.code, "DEFICIENCY_REQUIRED")
                continue
            return CheckRecord.all_subjects.get(pk=made["check_id"])

    def record_values_at_each_limit(self):
        today = self.when(0).date()
        self.found = {
            **{("Life jackets", n): self.outcome("Life jackets", quantity=n) for n in (5, 6, 7)},
            **{
                ("Fuel", value): self.outcome(
                    "Fuel", measurement={"value": value, "unit": "litres"}
                )
                for value in ("20.0", "19.9")
            },
        }
        with self.at(0, 12):
            for days in (0, -1):
                day = (today + timedelta(days=days)).isoformat()
                self.found["Flares", days] = self.outcome("Flares", observed_date=day)
            self.found["Flares", None] = self.outcome("Flares", outcome="FAILED")

    def record_lower_engine_hours(self):
        self.hours = [
            self.outcome(
                "Engine hours", outcome="PASSED", measurement={"value": value, "unit": "hours"}
            )
            for value in ("212.4", "180.0")
        ]

    def apply_template(self, asset_ids):
        return self.run_as(
            self.supervisor,
            check_templates.apply_template,
            template_id=self.template_id,
            expected_revision=1,
            asset_ids=asset_ids,
            skipped={},
            first_date=None,
        )

    def apply_template_after_stale_and_fresh_preview(self):
        # After the preview that showed four units without a checklist, one of them is started.
        self.save_items(self.units[3], [condition("Case")])
        self.stale = self.refusal(lambda: self.apply_template(self.units))
        self.after_stale = self.started(self.units)
        self.discard(self.units[3])
        self.apply_template(self.units)
        self.applied = {pk: self.items_of(pk) for pk in self.units}

    def start_checklist_from_copy(self):
        self.copy_from(self.boat, self.monitor_3)
        self.copied = self.publish_items(self.monitor_3)

    def publish_version_with_renamed_and_removed_items(self):
        self.old_version = self.version(self.boat).pk
        self.before = list(
            CheckRecord.all_subjects.filter(asset_id=self.boat).order_by("pk").values()
        )
        kept = [item for item in BOAT[1:] if item["name"] != "Fuel"]
        self.new_pins = self.publish_items(
            self.boat, [{**condition("Hull and keel"), "was": "Hull"}, *kept]
        )

    def request_excluded_kinds_and_quantity_checklist(self):
        drafts = EquipmentChecklistDraft.objects.count()
        quantity = str(uuid4())  # What Inventory counts in bulk is no asset, so it has no asset id.
        case = condition("Case")
        self.refused = [
            self.refusal(lambda items=items, pk=pk: self.save_items(pk, items))
            for pk, items in (
                *((self.boat, [{**case, "kind": kind}]) for kind in ("kit", "seal", "odometer")),
                (self.boat, [{**case, "section": "Bag"}]),
                (self.boat, [{**case, "heading": True}]),
                (self.boat, [{**case, "compartment_id": str(uuid4())}]),
                (self.boat, [{**case, "items": [condition("Strap")]}]),
            )
        ]
        self.no_quantity = self.refusal(lambda: self.save_items(quantity, [case]))
        with self.assertRaises(CheckError) as caught:
            self.record(self.new_pins["Hull and keel"], outcome="NOT_APPLICABLE")
        self.not_applicable = caught.exception.code
        self.saved_nothing = EquipmentChecklistDraft.objects.count() == drafts

    # Asserts --------------------------------------------------------------------------------------

    def exact_counts_limits_and_dates(self):
        self.assertEqual(
            {key: check.outcome for key, check in self.found.items()},
            {
                ("Life jackets", 5): "FAILED",
                ("Life jackets", 6): "PASSED",
                ("Life jackets", 7): "FAILED",
                ("Fuel", "20.0"): "PASSED",
                ("Fuel", "19.9"): "FAILED",
                ("Flares", 0): "PASSED",
                ("Flares", -1): "FAILED",
                ("Flares", None): "FAILED",
            },
        )
        self.assertIsNone(self.found["Flares", None].observed_date)
        self.assertEqual(
            [item["name"] for item in self.items_of(self.monitor_3)], [i["name"] for i in BOAT]
        )

    def asset_measurement_is_not_a_meter(self):
        """The lower value needed no confirmation, and no meter or rule knows either."""
        self.assertEqual(
            [f"{check.measurement_value:.1f}" for check in self.hours], ["212.4", "180.0"]
        )
        self.assertEqual({check.outcome for check in self.hours}, {"PASSED"})
        self.assertFalse(OdometerEntry.objects.exists() or EngineHoursEntry.objects.exists())
        self.assertFalse(MaintenanceRule.objects.exists())

    def template_applies_all_or_nothing(self):
        self.assertEqual((self.stale, self.after_stale), ("TEMPLATE_ASSETS_CHANGED", set()))
        self.assertEqual(self.started(self.units), set(self.units))

    def asset_checklists_are_independent(self):
        """A later change of the template or of one unit changes no other unit."""
        self.run_as(
            self.admin,
            check_templates.save_template,
            template_id=self.template_id,
            expected_revision=1,
            name="Portable suction unit",
            items=SUCTION[:1],
            schedule=None,
        )
        self.publish_items(self.units[0], [condition("Case")])
        now = {pk: self.items_of(pk) for pk in self.units}
        self.assertEqual([item["name"] for item in now[self.units[0]]], ["Case"])
        for pk in self.units[1:]:
            self.assertEqual(now[pk], self.applied[pk])
            self.assertEqual([item["name"] for item in now[pk]], ["Case", "Vacuum", "Canisters"])

    def copy_takes_no_history(self):
        self.assertFalse(CheckRecord.all_subjects.filter(asset_id=self.monitor_3).exists())
        self.assertFalse(Deficiency.all_subjects.filter(asset_id=self.monitor_3).exists())
        theirs = {pin["asset_item_id"] for pin in self.boat_pins.values()}
        self.assertFalse(theirs & {pin["asset_item_id"] for pin in self.copied.values()})

    def versions_keep_earlier_checks(self):
        checks = CheckRecord.all_subjects.filter(asset_id=self.boat).order_by("pk")
        self.assertEqual(list(checks.values()), self.before)
        self.assertEqual({check.asset_item_version_id for check in checks}, {self.old_version})
        old, new = self.boat_pins["Hull"], self.new_pins["Hull and keel"]
        self.assertEqual(new["asset_item_id"], old["asset_item_id"])
        self.assertNotIn("Fuel", self.new_pins)
        page = self.page("equipment-asset-check", self.boat, user=self.crew)
        self.assertContains(page, "Hull and keel")
        self.assertContains(page, "This item is no longer on the current checklist.", count=1)

    def excluded_kinds_not_offered(self):
        self.assertEqual(set(self.refused), {"INVALID_CHECKLIST_ITEM"})
        self.assertEqual(self.not_applicable, "INVALID_OUTCOME")
        self.assertTrue(self.saved_nothing)
        settings = self.page("equipment-checklist", self.boat)
        self.assertContains(settings, 'value="expiration_date"')
        for name in ("Seal", "Odometer", "Compartment", "Not Applicable"):
            self.assertNotContains(settings, name)
        # The pages that add an asset, start a checklist or apply a template say what a vehicle is.
        for page in (
            settings,
            self.page("equipment-asset-new"),
            self.page("equipment-maintenance-checklist-template-apply", self.template_id),
        ):
            self.assertContains(page, "another motor vehicle is a vehicle, never equipment")
            self.assertContains(page, "A trailer without an odometer is equipment")

    def quantity_has_no_checklist(self):
        self.assertEqual(self.no_quantity, "ASSET_NOT_FOUND")
