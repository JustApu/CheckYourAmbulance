"""Allocations: what a purchase is for and how its amount is shared (PAL-1 to PAL-3, AC-64)."""

from dataclasses import replace
from decimal import Decimal as D
from uuid import uuid4

from django.test import SimpleTestCase

from cya.accounts.models import Organization
from cya.core.audit_commands import Plan
from cya.purchasing import allocations
from cya.purchasing.allocations import (
    Allocation,
    Part,
    for_line,
    part_amounts,
    part_charges,
    share_charge,
    share_out,
)
from cya.purchasing.commands import PurchasingRefused, run
from cya.purchasing.models import MAX_PARTS, PurchaseAllocation
from cya.purchasing.tests.support import PurchasingCase

PERCENT, AMOUNT = "PERCENT", "AMOUNT"


def percent(*shares):
    return Allocation(PERCENT, D(100), tuple(Part(D(share)) for share in shares))


class ArithmeticTests(SimpleTestCase):
    def test_the_last_part_takes_the_rounding_difference(self):
        """PAL-2, AC-64(4)."""
        for total, shares, expected in (
            ("10.00", ("33.33", "33.33", "33.34"), ("3.33", "3.33", "3.34")),
            ("0.05", (50, 50), ("0.03", "0.02")),
            ("100.00", ("33.33", "33.33", "33.34"), ("33.33", "33.33", "33.34")),
            ("0.01", (50, 50), ("0.01", "0.00")),
            ("0.00", (60, 40), ("0.00", "0.00")),
            ("19.99", (100,), ("19.99",)),
            ("999999999999.99", ("0.01", "99.99"), ("100000000.00", "999899999999.99")),
        ):
            with self.subTest(total=total, shares=shares):
                parts = part_amounts(percent(*shares), D(total))
                self.assertEqual(parts, tuple(D(part) for part in expected))
                self.assertEqual(sum(parts), D(total))

    def test_parts_always_add_up_and_never_change_sign(self):
        for cents in range(0, 40):
            for count in (1, 2, 3, 4, 7, 50):
                for sign in (1, -1):
                    total = sign * D(cents).scaleb(-2)
                    parts = share_out(total, [1] * count)
                    self.assertEqual(sum(parts), total)
                    self.assertTrue(all(part * sign >= 0 for part in parts), (total, parts))

    def test_an_unknown_amount_stays_unknown(self):
        """PUR-7: never zero."""
        self.assertEqual(part_amounts(percent(60, 40), None), (None, None))

    def test_a_split_by_amount_is_its_parts_and_only_for_its_line(self):
        split = Allocation(AMOUNT, D("10.00"), (Part(D("2.50")), Part(D("7.50"))))
        self.assertEqual(part_amounts(split, D("10.00")), (D("2.50"), D("7.50")))
        with self.assertRaises(PurchasingRefused) as caught:
            part_amounts(split, D("10.01"))
        self.assertEqual(caught.exception.reason_code, "PARTS_DO_NOT_ADD_UP")

    def test_charges_follow_the_amounts_of_the_lines_or_their_quantities(self):
        """PAL-2: in proportion to the amounts, equally by quantity while one is unknown."""
        for charge, lines, expected in (
            ("10.00", ((D(75), D(1)), (D(25), D(9))), ("7.50", "2.50")),
            ("10.00", ((D(75), D(1)), (None, D(3))), ("2.50", "7.50")),
            ("-4.00", ((D(75), D(1)), (D(25), D(9))), ("-3.00", "-1.00")),
            ("9.00", ((D(0), D(1)), (D(0), D("0.5"))), ("6.00", "3.00")),
            ("10.00", ((D(1), D(1)),) * 3, ("3.33", "3.33", "3.34")),
        ):
            with self.subTest(charge=charge, lines=lines):
                shared = share_charge(D(charge), lines)
                self.assertEqual(shared, tuple(D(part) for part in expected))

    def test_a_line_shares_a_charge_as_it_is_split_itself(self):
        split = Allocation(AMOUNT, D("8.00"), (Part(D("2.00")), Part(D("6.00"))))
        self.assertEqual(part_charges(split, D("1.00")), (D("0.25"), D("0.75")))
        self.assertEqual(part_charges(percent(50, 50), D("0.05")), (D("0.03"), D("0.02")))

    def test_shares_need_whole_cents_and_something_to_go_by(self):
        for total in (1.5, D("0.001"), D("NaN"), D("Infinity"), D("1000000000000"), None):
            with self.subTest(total=total), self.assertRaises(PurchasingRefused):
                share_out(total, [1])
        for weights in ([], [0, 0], [1, -1]):
            with self.subTest(weights=weights), self.assertRaises(ValueError):
                share_out(D(1), weights)

    def test_a_line_has_its_own_allocation_or_the_default(self):
        default, own, nothing = percent(100), percent(50, 50), percent(100)
        self.assertIs(for_line(default, None), default)
        self.assertIs(for_line(default, own), own)
        self.assertIs(for_line(default, nothing), nothing)
        self.assertIsNone(for_line(None, None))


class AllocationTests(PurchasingCase):
    def setUp(self):
        super().setUp()
        self.training = self.add("COST_CENTER", "Training")
        self.house = self.add("PROJECT", "Open house")
        self.food = self.add("PROJECT", "Food", self.house)
        self.fuel = self.add("CATEGORY", "Fuel")
        self.station = self.add("LOCATION", "Station 2")

    def clean(self, *parts, basis=PERCENT, user=None, **options):
        return allocations.clean(user or self.admin, basis, parts, **options)

    def fault(self, code, *parts, **options):
        return self.refused(code, self.clean, *parts, **options)

    def save(self, *parts, **options):
        """Clean and store as a command of a request or an order will."""

        def prepare(actor):
            cleaned = self.clean(*parts, user=actor.user, **options)
            body = {}

            def apply(receipt, actor):
                body["id"] = allocations.store(cleaned, receipt, actor)

            prepare.stored = body
            return Plan(response_body={"code": "TEST"}, apply=apply)

        run(
            "PURCHASE_ALLOCATION_TEST",
            {"parts": len(parts)},
            prepare,
            group="manage_orders",
            agency_lock=False,
            context=self.context(),
        )
        return prepare.stored["id"]

    def load(self, allocation_id):
        return allocations.load(self.organization_id, [allocation_id])[allocation_id]

    def test_an_allocation_names_any_of_the_lists_and_is_read_back(self):
        saved = self.save(
            Part(D(60), category_id=self.fuel, cost_center_id=self.training),
            Part(D("39.5"), project_id=self.food, location_id=self.station),
            Part(D("0.5")),
        )
        read = self.load(saved)
        self.assertEqual((read.basis, read.total), (PERCENT, D(100)))
        self.assertEqual([part.share for part in read.parts], [D(60), D("39.50"), D("0.50")])
        first, second, rest = read.parts
        self.assertEqual((first.category_name, first.cost_center_name), ("Fuel", "Training"))
        self.assertEqual(
            (second.project_name, second.location_name), ("Open house / Food", "Station 2")
        )
        self.assertEqual(
            {value for name, value in vars(rest).items() if name != "share"}, {None, ""}
        )

    def test_an_earlier_allocation_keeps_the_names_it_had(self):
        """PAL-3."""
        saved = self.save(Part(D(100), project_id=self.food))
        self.change(self.food, name="Catering", parent_id=None)
        self.retire(self.food)
        part = self.load(saved).parts[0]
        self.assertEqual((part.project_id, part.project_name), (self.food, "Open house / Food"))

    def test_a_retired_value_cannot_be_chosen_but_may_stay(self):
        """PAL-3, AC-64(5)."""
        earlier = self.load(self.save(Part(D(100), cost_center_id=self.training)))
        self.change(self.training, name="Education")
        chosen = Part(D(100), cost_center_id=self.training)
        # While it is in use, a revision has its name now.
        self.assertEqual(self.clean(chosen, kept=[earlier]).parts[0].cost_center_name, "Education")
        self.retire(self.training)
        self.assertEqual(self.fault("VALUE_RETIRED", chosen).field, "cost_center")
        self.assertEqual(self.clean(chosen, kept=[earlier]).parts[0].cost_center_name, "Training")
        # It stays also when the split around it changes.
        split = self.clean(replace(chosen, share=D(50)), Part(D(50)), kept=[earlier])
        self.assertEqual(split.parts[0].cost_center_name, "Training")
        self.retire(self.fuel)
        both = Part(D(100), cost_center_id=self.training, category_id=self.fuel)
        self.assertEqual(self.fault("VALUE_RETIRED", both, kept=[earlier]).field, "category")

    def test_a_value_is_of_its_own_list_and_agency(self):
        for field, value in (
            ("category", self.training),
            ("cost_center", self.house),
            ("project", self.fuel),
            ("location", self.fuel),
            ("location", str(uuid4())),
        ):
            with self.subTest(field=field, value=value):
                part = Part(D(100), **{f"{field}_id": value})
                self.assertEqual(self.fault("VALUE_NOT_FOUND", part).field, field)
        self.fault("INVALID_VALUE", Part(D(100), project_id="Open house"))
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.admin.organization = other
        self.fault("VALUE_NOT_FOUND", Part(D(100), project_id=self.house))

    def test_parts_must_add_up_exactly(self):
        """PAL-2, AC-64(4)."""
        for shares in ((50, 49), (50, "50.01"), ("33.33",) * 3, (100, 100)):
            with self.subTest(shares=shares):
                parts = [Part(D(share), project_id=self.house) for share in shares]
                self.fault("PARTS_DO_NOT_ADD_UP", *parts)
        parts = (Part(D("2.50"), project_id=self.house), Part(D("7.50")))
        cleaned = self.clean(*parts, basis=AMOUNT, line_total=D(10))
        self.assertEqual((cleaned.basis, cleaned.total), (AMOUNT, D("10.00")))
        for total in (D("10.01"), D("9.99"), D(0)):
            with self.subTest(total=total):
                self.fault("PARTS_DO_NOT_ADD_UP", *parts, basis=AMOUNT, line_total=total)
        self.assertEqual(self.load(self.save(*parts, basis=AMOUNT, line_total=D(10))), cleaned)

    def test_a_split_by_amount_needs_a_line_whose_amount_is_known(self):
        part = Part(D(10))
        self.fault("AMOUNT_NEEDS_TOTAL", part, basis=AMOUNT)
        self.fault("DEFAULT_BY_PERCENT", part, basis=AMOUNT, line_total=D(10), default=True)
        self.clean(Part(D(100)), default=True)

    def test_what_is_entered_is_checked(self):
        for share in (D(0), D(-1), D("0.001"), D("NaN"), 100, "100", None):
            with self.subTest(share=share):
                self.assertEqual(self.fault("INVALID_ALLOCATION", Part(share)).field, "share")
        self.fault("INVALID_ALLOCATION", Part(D(100)), basis="HALF")
        self.fault("INVALID_ALLOCATION", "everything")
        self.fault("PART_COUNT")
        self.fault("PART_COUNT", *[Part(D(1))] * (MAX_PARTS + 1))
        half = Part(D(50), project_id=self.house)
        self.fault("DUPLICATE_PART", half, half)
        self.fault("DUPLICATE_PART", Part(D(50)), Part(D(50)))
        self.clean(half, replace(half, cost_center_id=self.training))

    def test_a_name_sent_for_a_list_value_is_ignored(self):
        part = Part(D(100), project_id=self.house, project_name="Forged", category_name="Forged")
        cleaned = self.clean(part).parts[0]
        self.assertEqual((cleaned.project_name, cleaned.category_name), ("Open house", ""))

    def test_without_the_other_modules_a_vehicle_an_asset_or_a_place_is_named_in_text(self):
        """PAL-1, PUR-1: Purchasing alone has no record of them."""
        text = {
            "vehicle_name": " Medic  1 ",
            "asset_name": "Monitor",
            "storage_location_name": "Shed",
        }
        part = self.load(self.save(Part(D(100), **text))).parts[0]
        self.assertEqual(
            (part.vehicle_name, part.asset_name, part.storage_location_name),
            ("Medic 1", "Monitor", "Shed"),
        )
        for field in ("vehicle", "asset", "storage_location"):
            with self.subTest(field=field):
                part = Part(D(100), **{f"{field}_id": str(uuid4())})
                self.assertEqual(self.fault("RECORD_NOT_FOUND", part).field, field)
                part = Part(D(100), **{f"{field}_name": "x" * 121})
                self.assertEqual(self.fault("INVALID_VALUE", part).field, field)
        half = Part(D(50), vehicle_name="Medic 1")
        self.fault("DUPLICATE_PART", half, replace(half, vehicle_name="medic 1"))

    def test_another_agencys_allocations_are_not_read(self):
        saved = self.save(Part(D(100)))
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.assertEqual(allocations.load(str(other.pk), [saved]), {})
        self.assertEqual(PurchaseAllocation.objects.count(), 1)
