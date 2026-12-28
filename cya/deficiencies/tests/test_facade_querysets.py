"""The organization-filtered queryset functions of the Ambulance checks facade (issue #743).

Inventory reads vehicles, inspection items, problems and problem evidence through them. Each
returns an unevaluated queryset for one organization and never another's rows, and the caller's
own filters, orderings and slices still apply.
"""

from uuid import uuid4

from django.db.models.query import QuerySet

from cya.accounts.models import Organization
from cya.checklists.models import Item, Vehicle
from cya.checks.models import CheckRecord
from cya.deficiencies.models import Deficiency, DeficiencyEvidence
from cya.deficiencies.tests.support import DeficiencyCase
from cya.vehicle_checks import facade


class FacadeQuerysetTests(DeficiencyCase):
    def setUp(self):
        super().setUp()
        self.failed()
        self.other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.foreign_vehicle = Vehicle.objects.create(
            organization=self.other, display_name="Synthetic foreign vehicle"
        )
        self.foreign_item = Item.objects.create(
            organization=self.other, label="Synthetic foreign item"
        )

    def functions(self):
        return {
            "vehicles": (facade.vehicles, Vehicle),
            "inspection_items": (facade.inspection_items, Item),
            "problems": (facade.problems, Deficiency),
            "problem_evidence": (facade.problem_evidence, DeficiencyEvidence),
        }

    def test_each_function_returns_an_unevaluated_queryset_of_its_model(self):
        for name, (function, model) in self.functions().items():
            with self.subTest(name=name):
                rows = function(self.org.pk)
                self.assertIsInstance(rows, QuerySet)
                self.assertIs(rows.model, model)
                self.assertIsNone(rows._result_cache)

    def test_each_function_returns_only_the_organizations_own_rows(self):
        own = {
            "vehicles": set(
                Vehicle.objects.filter(organization=self.org).values_list("pk", flat=True)
            ),
            "inspection_items": set(
                Item.objects.filter(organization=self.org).values_list("pk", flat=True)
            ),
            "problems": set(Deficiency.objects.values_list("pk", flat=True)),
            "problem_evidence": set(DeficiencyEvidence.objects.values_list("pk", flat=True)),
        }
        for name, (function, _model) in self.functions().items():
            with self.subTest(name=name):
                self.assertTrue(own[name], "the fixture has rows to find")
                self.assertEqual(set(function(self.org.pk).values_list("pk", flat=True)), own[name])

    def test_another_organizations_function_never_returns_this_organizations_rows(self):
        for name, (function, _model) in self.functions().items():
            with self.subTest(name=name):
                rows = function(self.other.pk)
                self.assertEqual(
                    set(rows.values_list("organization_id", flat=True)) - {self.other.pk}, set()
                )
        self.assertEqual(
            list(facade.vehicles(self.other.pk).values_list("pk", flat=True)),
            [self.foreign_vehicle.pk],
        )
        self.assertEqual(
            list(facade.inspection_items(self.other.pk).values_list("pk", flat=True)),
            [self.foreign_item.pk],
        )
        self.assertFalse(facade.problems(self.other.pk).exists())
        self.assertFalse(facade.problem_evidence(self.other.pk).exists())

    def test_each_query_is_scoped_to_the_organization_it_was_given(self):
        # The problems and evidence tables hold rows of one organization in this fixture, so a
        # dropped filter would still return the right rows here. Prove the scope in the query.
        for name, (function, _model) in self.functions().items():
            for org in (self.org, self.other):
                with self.subTest(name=name, org=org.name):
                    sql, params = function(org.pk).query.sql_with_params()
                    self.assertIn("organization_id", sql)
                    self.assertEqual([str(p) for p in params].count(str(org.pk)), 1)

    def test_problem_evidence_query_excludes_non_vehicle_subjects(self):
        # The current schema has no asset-owned deficiencies yet. Keep the public Vehicle checks
        # reader fail-closed in SQL, then add a real asset-evidence row assertion with issue #836.
        sql, _params = facade.problem_evidence(self.org.pk).query.sql_with_params()
        self.assertIn("vehicle_id", sql)
        self.assertIn("IS NOT NULL", sql.upper())

    def test_an_unknown_organization_gets_nothing(self):
        for name, (function, _model) in self.functions().items():
            with self.subTest(name=name):
                self.assertFalse(function(str(uuid4())).exists())

    def test_the_callers_own_filters_orderings_and_slices_still_apply(self):
        vehicle = facade.vehicles(self.org.pk).filter(pk=self.vehicle.pk).first()
        self.assertEqual(vehicle.pk, self.vehicle.pk)
        # A vehicle of another organization is not found by its key through this organization.
        self.assertIsNone(facade.vehicles(self.org.pk).filter(pk=self.foreign_vehicle.pk).first())
        self.assertIsNone(
            facade.inspection_items(self.org.pk).filter(pk=self.foreign_item.pk).first()
        )
        ordered = list(facade.vehicles(self.org.pk).order_by("display_name", "id")[:1])
        self.assertEqual(len(ordered), 1)
        evidence = facade.problem_evidence(self.org.pk).select_related("check_record").first()
        self.assertIsInstance(evidence.check_record, CheckRecord)

    def test_batch_labels_and_problem_contexts_are_scoped_to_the_requested_organization(self):
        result = self.failed(item=self.suction)
        problem = Deficiency.objects.get(pk=result.body["deficiency_ids"][0])

        self.assertEqual(
            facade.vehicle_labels(self.org.pk, [self.vehicle.pk, self.foreign_vehicle.pk]),
            {str(self.vehicle.pk): self.vehicle.display_name},
        )
        self.assertEqual(
            facade.inspection_item_labels(self.org.pk, [self.suction.pk, self.foreign_item.pk]),
            {str(self.suction.pk): self.suction.label},
        )
        self.assertEqual(
            facade.vehicle_contexts(self.org.pk, [self.vehicle.pk, self.foreign_vehicle.pk]),
            {
                str(self.vehicle.pk): facade.VehicleContext(
                    self.vehicle.pk, self.vehicle.display_name, self.vehicle.active
                )
            },
        )
        self.assertEqual(
            facade.inspection_item_contexts(self.org.pk, [self.suction.pk, self.foreign_item.pk]),
            {
                str(self.suction.pk): facade.InspectionItemContext(
                    self.suction.pk, self.suction.label
                )
            },
        )
        self.assertTrue(facade.inspection_item_exists(self.org.pk, self.suction.pk))
        self.assertFalse(facade.inspection_item_exists(self.org.pk, self.foreign_item.pk))
        self.assertEqual(
            [vehicle.pk for vehicle in facade.vehicle_options(self.org.pk)],
            list(
                Vehicle.objects.filter(organization=self.org)
                .order_by("display_name", "id")
                .values_list("pk", flat=True)
            ),
        )
        context = facade.problem_contexts(self.org.pk, [problem.pk, uuid4()])[str(problem.pk)]
        self.assertEqual(context.item_id, str(self.suction.pk))
        self.assertEqual(context.vehicle_id, str(self.vehicle.pk))
        self.assertEqual(context.summary, problem.summary)
        self.assertTrue(context.vehicle_active)

        self.assertEqual(facade.vehicle_labels(self.other.pk, [self.vehicle.pk]), {})
        self.assertEqual(facade.inspection_item_labels(self.other.pk, [self.suction.pk]), {})
        self.assertEqual(facade.problem_contexts(self.other.pk, [problem.pk]), {})
        self.assertIsNone(
            facade.problem_quantity_evidence(
                self.other.pk, problem.pk, self.suction.pk, self.vehicle.pk
            )
        )
