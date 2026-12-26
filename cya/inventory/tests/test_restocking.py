"""Restocking from a problem: the read-only panel and its suggestion (SPEC 10.16 INT-1, INT-3,
INT-4, AC-55; LOT-4, MOV-5, CHK-11; issue #610)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("vehicle_checks")

import datetime
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.test import RequestFactory
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.authorization.inventory_bootstrap import bootstrap_inventory_access
from cya.core.audit_commands import CommandRefused
from cya.deficiencies.closure import close_administrator
from cya.deficiencies.models import Deficiency, DeficiencyEvent, DeficiencyProjection
from cya.deficiencies.tests.support import DeficiencyCase
from cya.inventory import (
    catalog,
    holds,
    item_catalog_map,
    ledger,
    restocking,
    stock,
    units,
    withdrawals,
)
from cya.inventory.commands import create_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import CatalogItem, CatalogVariant, InventoryWithdrawalLine
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.agency_case import InventoryAuditCleanup

BOTH_MODULES = frozenset({INVENTORY, VEHICLE_CHECKS})
LATER = "2030-01-31"
GLOVES = {
    "internal_id": "GLV-1",
    "name": "Synthetic exam glove",
    "base_unit": "each",
    "kind": "INVENTORY",
    "tracking_mode": "CONSUMABLE",
    "lot_policy": "OPTIONAL",
    "expiry_policy": "OPTIONAL",
}
GOWNS = {**GLOVES, "internal_id": "GWN-1", "name": "Synthetic isolation gown"}


class RestockingCase(InventoryAuditCleanup, DeficiencyCase):
    """Vehicle A's checklist counts Synthetic masks (target 6, in MASK_UNIT); the agency has both
    modules, the masks are mappable to stocked catalog items, and two ordinary locations exist."""

    MASK_UNIT = None

    def setUp(self):
        super().setUp()
        if self.MASK_UNIT is not None:
            # Checklist validation gives a QUANTITY item no unit (``_quantity_and_unit``), so the
            # unit is supplied where restocking reads the check evidence. The panel and the linked
            # withdrawal both use it.
            found = restocking.problem_quantity_evidence
            unit = self.MASK_UNIT

            def with_unit(organization_id, problem_id, item_id, vehicle_id):
                evidence = found(organization_id, problem_id, item_id, vehicle_id)
                if evidence is None:
                    return None
                return SimpleNamespace(
                    expected_quantity=evidence.expected_quantity,
                    observed_quantity=evidence.observed_quantity,
                    unit=unit,
                )

            self.enterContext(mock.patch.object(restocking, "problem_quantity_evidence", with_unit))
        self.enterContext(test_agency_modules(BOTH_MODULES))
        self.enterContext(test_agency_modules(BOTH_MODULES, agency_id=str(self.org.pk)))
        bootstrap_inventory_access(str(self.org.pk))
        self.gloves = self.catalog_item(GLOVES)
        self.shelf = self.location("Synthetic supply shelf")
        self.back_room = self.location("Synthetic back room")

    @contextmanager
    def only(self, keys):
        """The agency has exactly these modules for the block."""
        with (
            test_agency_modules(keys),
            test_agency_modules(keys, agency_id=str(self.org.pk)),
        ):
            yield

    # Commands ---------------------------------------------------------------------------------

    def invoke(self, command, actor=None, **kwargs):
        return command(**kwargs, **self.context(actor or self.admin))

    def refusal(self, command, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(command, actor, **kwargs)
        return raised.exception.reason_code

    def catalog_item(self, values):
        return self.invoke(catalog.create_item, values=values).body["item_id"]

    def variant(self, item_id, internal_id):
        return self.invoke(
            catalog.create_variant,
            item_id=item_id,
            values={"internal_id": internal_id, "attributes": {"Size": internal_id[-1]}},
        ).body["variant_id"]

    def location(self, name, kind="ORDINARY"):
        return self.invoke(create_location, name=name, kind=kind).body["location_id"]

    def unit(self, item_id, name, base_quantity):
        return self.invoke(
            units.add_unit, item_id=item_id, unit=name, base_quantity=base_quantity
        ).body["unit_conversion_id"]

    def receive(self, location_id, quantity, item_id=None, variant_id=None, **extra):
        line = {
            "item_id": item_id or self.gloves,
            "location_id": location_id,
            "quantity": quantity,
            "lot": "L1",
            "expiry": LATER,
            **extra,
        }
        if variant_id is not None:
            line["variant_id"] = variant_id
        return self.invoke(ledger.post_transaction, transaction_type="RECEIPT", lines=[line]).body[
            "transaction_id"
        ]

    def receive_expired(self, location_id, quantity):
        expiry = (stock.agency_today(self.org) - datetime.timedelta(days=1)).isoformat()
        return self.invoke(
            ledger.post_transaction,
            transaction_type="RECEIPT",
            lines=[
                {
                    "item_id": self.gloves,
                    "location_id": location_id,
                    "quantity": quantity,
                    "lot": "EXPIRED",
                    "expiry": expiry,
                }
            ],
            effective_at=timezone.now() - datetime.timedelta(days=2),
            reason="Synthetic late receipt",
        )

    def map(self, catalog_item=None, variant_id=None, item=None):
        return self.invoke(
            item_catalog_map.map_item,
            inspection_item_id=str((item or self.masks).pk),
            catalog_item_id=catalog_item or self.gloves,
            variant_id=variant_id,
        )

    def allow(self, permission, location_id=None, role="SUPERVISOR"):
        set_inventory_grant(
            built_in_role=role,
            permission=permission,
            location_id=location_id,
            effect="ALLOW",
            **self.context(self.admin),
        )

    # Problems ---------------------------------------------------------------------------------

    def problem(self, quantity=2, item=None, **fields):
        """A problem reported from a count of the masks (or a check of another item)."""
        item = item or self.masks
        if item == self.masks:
            fields.setdefault("outcome", None)
            fields["quantity"] = quantity
        result = self.failed(item, **fields)
        return Deficiency.objects.select_related("vehicle", "item").get(
            pk=result.body["deficiency_ids"][0]
        )

    def close(self, deficiency):
        newest = DeficiencyEvent.objects.filter(deficiency_id=deficiency.pk).latest("sequence")
        close_administrator(
            deficiency_id=str(deficiency.pk),
            explanation="Synthetic closure: the masks were restocked from another vehicle.",
            expected_event_id=str(newest.pk),
            **self.context(self.admin),
        )

    def panel(self, deficiency, user=None):
        return restocking.panel(user or self.admin, deficiency.pk)

    def deactivate(self, item_id, variant_id=None):
        if variant_id is None:
            revision = CatalogItem.objects.get(pk=item_id).revision
            self.invoke(catalog.set_item_active, item_id=item_id, revision=revision, active=False)
            return
        revision = CatalogVariant.objects.get(pk=variant_id).revision
        self.invoke(
            catalog.set_variant_active,
            item_id=item_id,
            variant_id=variant_id,
            revision=revision,
            active=False,
        )

    def totals(self, panel):
        return {target.label: target.total for target in panel.targets}


class PanelTests(RestockingCase):
    def test_the_panel_shows_usable_stock_only_where_the_user_may_draft_a_withdrawal(self):
        self.map()
        self.receive(self.shelf, 5)
        self.receive(self.back_room, 3)
        deficiency = self.problem()
        label = "Synthetic exam glove (GLV-1)"
        # Without grants the panel is shown with nothing usable and no withdrawal to start.
        found = self.panel(deficiency, self.supervisor)
        self.assertEqual(self.totals(found), {label: 0})
        self.assertFalse(found.may_start)
        # Withdraw alone is not enough: drafting needs view stock there too (MOV-5, IAZ-1).
        self.allow("withdraw", self.shelf)
        self.assertEqual(self.totals(self.panel(deficiency, self.supervisor)), {label: 0})
        self.allow("view_stock", self.shelf)
        # View stock alone at the back room does not add it.
        self.allow("view_stock", self.back_room)
        found = self.panel(deficiency, self.supervisor)
        self.assertEqual(self.totals(found), {label: 5})
        self.assertEqual(
            [row.location for row in found.targets[0].rows], ["Synthetic supply shelf"]
        )
        self.assertTrue(found.may_start)
        # An administrator with the agency-wide grants sees both locations.
        self.assertEqual(self.totals(self.panel(deficiency)), {label: 8})

    def test_expired_and_quarantined_stock_is_not_shown(self):
        self.map()
        quarantine = self.location("Synthetic quarantine bin", kind="QUARANTINE")
        self.receive(self.shelf, 4)
        self.receive_expired(self.shelf, 3)
        self.receive(quarantine, 2)
        found = self.panel(self.problem())
        self.assertEqual(self.totals(found), {"Synthetic exam glove (GLV-1)": 4})
        self.assertEqual([row.lot for row in found.targets[0].rows], ["L1"])

    def test_held_stock_is_left_out_of_the_panel_and_the_linked_withdrawal(self):  # 7798288576
        self.map()
        self.receive(self.shelf, 5)
        self.receive(self.back_room, 3)
        self.invoke(
            holds.place_hold,
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=self.shelf,
            item_id=self.gloves,
            quantity=4,
            reason="Synthetic hold",
        )
        deficiency = self.problem(quantity=4)
        found = self.panel(deficiency)
        self.assertEqual(self.totals(found), {"Synthetic exam glove (GLV-1)": 4})
        self.assertEqual(
            sorted((row.location, row.quantity) for row in found.targets[0].rows),
            [("Synthetic back room", 3), ("Synthetic supply shelf", 1)],
        )
        # The shelf has more stock, but most is held: the line goes to the back room.
        plan = restocking.link_plan(self.admin, deficiency.pk)
        (line,) = plan.lines
        self.assertEqual(line["location_id"], self.back_room)
        self.assertEqual(sum(pick["quantity"] for pick in line["picks"]), 2)

    def test_a_whole_item_mapping_shows_each_active_variant_on_its_own_row(self):
        gowns = self.catalog_item(GOWNS)
        small = self.variant(gowns, "GWN-1-S")
        large = self.variant(gowns, "GWN-1-L")
        self.receive(self.shelf, 2, item_id=gowns, variant_id=small)
        self.receive(self.back_room, 7, item_id=gowns, variant_id=large)
        self.map(gowns)
        found = self.panel(self.problem())
        self.assertEqual(
            self.totals(found),
            {
                "Synthetic isolation gown · Size: L · each": 7,
                "Synthetic isolation gown · Size: S · each": 2,
            },
        )
        self.assertEqual(
            [target.variant.internal_id for target in found.targets], ["GWN-1-L", "GWN-1-S"]
        )

    def test_a_variant_mapping_shows_only_that_variant(self):
        gowns = self.catalog_item(GOWNS)
        small = self.variant(gowns, "GWN-1-S")
        large = self.variant(gowns, "GWN-1-L")
        self.receive(self.shelf, 2, item_id=gowns, variant_id=small)
        self.receive(self.shelf, 7, item_id=gowns, variant_id=large)
        self.map(gowns, variant_id=small)
        found = self.panel(self.problem())
        self.assertEqual(self.totals(found), {"Synthetic isolation gown · Size: S · each": 2})


class DeactivatedTargetTests(RestockingCase):
    """A mapping whose catalog item or variant is deactivated after it was made offers no
    restocking target (issue #610 review)."""

    def test_a_deactivated_item_drops_its_mapping_from_the_panel_and_link(self):
        self.map()
        self.receive(self.shelf, 5)
        deficiency = self.problem()
        self.assertIsNotNone(self.panel(deficiency))
        self.deactivate(self.gloves)
        self.assertIsNone(self.panel(deficiency))
        self.assertIsNone(
            withdrawals.linkable_deficiency(str(self.org.pk), str(deficiency.pk), user=self.admin)
        )

    def test_a_deactivated_mapped_variant_is_not_offered(self):
        gowns = self.catalog_item(GOWNS)
        small = self.variant(gowns, "GWN-1-S")
        large = self.variant(gowns, "GWN-1-L")
        self.receive(self.shelf, 2, item_id=gowns, variant_id=small)
        self.receive(self.shelf, 7, item_id=gowns, variant_id=large)
        self.map(gowns, variant_id=small)
        self.map(gowns)
        deficiency = self.problem()
        self.deactivate(gowns, small)
        # The variant mapping drops out; the whole-item mapping offers only the active variant.
        self.assertEqual(
            self.totals(self.panel(deficiency)), {"Synthetic isolation gown · Size: L · each": 7}
        )
        self.assertEqual(
            [
                str(m.catalog_variant.pk) if m.catalog_variant else None
                for m in item_catalog_map.restocking_mappings(str(self.org.pk), self.masks.pk)
            ],
            [None],
        )


class SuggestionTests(RestockingCase):
    def test_the_suggestion_is_the_target_less_the_count(self):
        self.map()
        found = self.panel(self.problem(quantity=2))
        self.assertEqual(found.suggestion, restocking.Suggestion(4, "", 6, 2))
        self.assertEqual(found.suggestion_text, "Suggested: 4 (target 6, counted 2)")

    def test_no_suggestion_without_a_count_or_when_nothing_is_missing(self):
        self.map()
        self.map(item=self.suction)
        # A problem from a presence check has no count.
        self.assertIsNone(self.panel(self.problem(item=self.suction)).suggestion)
        # A count at or above the target suggests nothing: here the target the count is judged
        # against is lowered to the count (2) and then below it.
        counted = self.problem(quantity=2)
        real = restocking.problem_quantity_evidence
        for target in (2, 1):

            def lowered(organization_id, problem_id, item_id, vehicle_id, target=target):
                evidence = real(organization_id, problem_id, item_id, vehicle_id)
                if evidence is None:
                    return None
                return SimpleNamespace(
                    unit=evidence.unit,
                    expected_quantity=target,
                    observed_quantity=evidence.observed_quantity,
                )

            with (
                self.subTest(target=target),
                mock.patch.object(restocking, "problem_quantity_evidence", lowered),
            ):
                self.assertIsNone(restocking.suggestion(counted, self.org.pk))
        self.assertEqual(restocking.suggestion(counted, self.org.pk).quantity, 4)
        # A count of another item supporting the problem is not its count (CHK-11).
        presence = self.problem(item=self.suction)
        self.failed(
            self.masks, deficiency={"existing_id": str(presence.pk)}, quantity=2, outcome=None
        )
        self.assertIsNone(self.panel(presence).suggestion)


class BoxSuggestionTests(RestockingCase):
    MASK_UNIT = "boxes"

    def test_the_suggestion_is_in_the_inspection_items_unit(self):
        self.map()
        found = self.panel(self.problem(quantity=1))
        self.assertEqual(found.suggestion, restocking.Suggestion(5, "boxes", 6, 1))
        self.assertEqual(found.suggestion_text, "Suggested: 5 boxes (target 6, counted 1)")


class VisibilityTests(RestockingCase):
    def test_a_closed_problem_still_shows_the_panel(self):
        self.map()
        self.receive(self.shelf, 5)
        deficiency = self.problem()
        self.close(deficiency)
        status = DeficiencyProjection.objects.get(deficiency=deficiency).status
        self.assertEqual(status, "CLOSED_ADMINISTRATOR")
        found = self.panel(deficiency)
        self.assertIsNotNone(found)
        self.assertEqual(self.totals(found), {"Synthetic exam glove (GLV-1)": 5})
        self.assertEqual(found.suggestion.quantity, 4)

    def test_no_panel_without_an_inspection_item_or_a_current_mapping(self):
        deficiency = self.problem()
        self.assertIsNone(self.panel(deficiency))
        mapped = self.map()
        self.assertIsNotNone(self.panel(deficiency))
        self.invoke(
            item_catalog_map.unmap_item,
            inspection_item_id=str(self.masks.pk),
            catalog_item_id=self.gloves,
            expected_revision=mapped.body["revision"],
        )
        self.assertIsNone(self.panel(deficiency))
        # A vehicle-level problem names no inspection item, so nothing can be mapped.
        whole_vehicle = Deficiency(
            organization_id=self.org.pk, vehicle=self.vehicle, item=None, summary="x"
        )
        self.assertIsNone(self.panel(whole_vehicle))

    def test_no_panel_with_one_module(self):
        self.map()
        deficiency = self.problem()
        for keys in ({INVENTORY}, {VEHICLE_CHECKS}):
            with self.subTest(modules=keys), self.only(keys):
                self.assertIsNone(self.panel(deficiency))
                self.assertIsNone(restocking.link_plan(self.admin, deficiency.pk))

    def test_another_agencys_problem_shows_nothing(self):
        self.map()
        self.receive(self.shelf, 5)
        deficiency = self.problem()
        other = Organization.objects.create(name="Synthetic other agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other, email="synthetic.stranger@example.org", display_name="X"
        )
        with test_agency_modules(BOTH_MODULES, agency_id=str(other.pk)):
            self.assertIsNone(restocking.panel(stranger, deficiency.pk))
            self.assertIsNone(restocking.link_plan(stranger, deficiency.pk))
            self.assertIsNone(withdrawals.linkable_deficiency(str(other.pk), str(deficiency.pk)))
        self.assertIsNone(withdrawals.linkable_deficiency(str(self.org.pk), str(uuid4())))
        self.assertIsNotNone(withdrawals.linkable_deficiency(str(self.org.pk), str(deficiency.pk)))


class ProblemPageTests(RestockingCase):
    def page(self, deficiency, user=None):
        from cya.inspections.workflow_views import deficiency as deficiency_page

        request = RequestFactory().get(f"/problems/{deficiency.pk}/")
        request.cya_user = user or self.admin
        return deficiency_page(request, deficiency_id=str(deficiency.pk))

    def test_the_problem_page_shows_the_panel_and_the_linked_withdrawal_start(self):
        self.map()
        self.receive(self.shelf, 5)
        deficiency = self.problem()
        response = self.page(deficiency)
        self.assertContains(response, "Restocking")
        self.assertContains(response, "Suggested: 4 (target 6, counted 2)")
        self.assertContains(response, f"/inventory/withdrawals/new/?deficiency={deficiency.pk}")

    def test_an_inventory_failure_leaves_the_problem_page_working(self):
        self.map()
        deficiency = self.problem()
        with (
            mock.patch(
                "cya.inventory.restocking.panel", side_effect=RuntimeError("Synthetic failure")
            ),
            self.assertLogs("cya.inspections.workflow_views", level="ERROR") as logs,
        ):
            response = self.page(deficiency)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Stock unavailable")
        self.assertContains(response, deficiency.summary)
        self.assertNotIn("Synthetic failure", " ".join(logs.output))


class OverlappingMappingTests(RestockingCase):
    """A whole-item mapping and a mapping of one of its variants may both be current (issue #610
    review): each variant and each stock group is offered once."""

    def gowns(self, *variants):
        gowns = self.catalog_item(GOWNS)
        return gowns, [self.variant(gowns, internal_id) for internal_id in variants]

    def test_the_panel_lists_each_variant_once(self):
        gowns, (small, large) = self.gowns("GWN-1-S", "GWN-1-L")
        self.receive(self.shelf, 2, item_id=gowns, variant_id=small)
        self.receive(self.back_room, 7, item_id=gowns, variant_id=large)
        self.map(gowns)
        self.map(gowns, variant_id=small)
        found = self.panel(self.problem())
        self.assertEqual(
            [(target.label, target.total, len(target.rows)) for target in found.targets],
            [
                ("Synthetic isolation gown · Size: L · each", 7, 1),
                ("Synthetic isolation gown · Size: S · each", 2, 1),
            ],
        )

    def test_several_variants_give_no_lines_and_one_choice_row(self):
        gowns, (small, _large) = self.gowns("GWN-1-S", "GWN-1-L")
        self.receive(self.shelf, 10, item_id=gowns, variant_id=small)
        self.map(gowns)
        self.map(gowns, variant_id=small)
        plan = restocking.link_plan(self.admin, self.problem().pk)
        self.assertEqual(plan.lines, [])
        (seed,) = plan.seeds
        self.assertEqual(seed["target"], "")
        self.assertEqual(len(seed["choices"]), 2)
        self.assertEqual(len({value for value, _label in seed["choices"]}), 2)

    def test_one_active_variant_mapped_both_ways_is_one_target_and_one_line(self):
        gowns, (small,) = self.gowns("GWN-1-S")
        self.receive(self.shelf, 10, item_id=gowns, variant_id=small)
        self.map(gowns)
        self.map(gowns, variant_id=small)
        deficiency = self.problem(quantity=2)
        plan = restocking.link_plan(self.admin, deficiency.pk)
        self.assertEqual(plan.seeds, [])
        (line,) = plan.lines
        self.assertEqual((line["item_id"], line["variant_id"], line["quantity"]), (gowns, small, 4))
        withdrawal_id = self.invoke(
            withdrawals.create_withdrawal,
            header=plan.header,
            lines=plan.lines,
            deficiency_id=str(deficiency.pk),
        ).body["withdrawal_id"]
        self.assertEqual(
            InventoryWithdrawalLine.objects.filter(withdrawal_id=withdrawal_id).count(), 1
        )

    def test_one_active_variant_reached_only_through_the_whole_item_is_chosen(self):
        # Not named by any mapping, so it stays the user's choice (no line), as before.
        gowns, (small,) = self.gowns("GWN-1-S")
        self.receive(self.shelf, 10, item_id=gowns, variant_id=small)
        self.map(gowns)
        plan = restocking.link_plan(self.admin, self.problem().pk)
        self.assertEqual(plan.lines, [])
        (seed,) = plan.seeds
        self.assertEqual(
            seed["choices"], [(f"{gowns}/{small}", "Synthetic isolation gown · Size: S · each")]
        )
