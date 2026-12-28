from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.http import Http404
from django.test import SimpleTestCase

from cya.inspections import workflow_views


def undecorated(view):
    while hasattr(view, "__wrapped__"):
        view = view.__wrapped__
    return view


class VehicleSubjectFilterTests(SimpleTestCase):
    @patch("cya.inspections.workflow_views.reverse", return_value="/problems")
    @patch("cya.inspections.workflow_views.render", return_value="response")
    @patch("cya.inspections.workflow_views._paginated_page")
    @patch("cya.inspections.workflow_views._deficiency_filters")
    @patch("cya.inspections.workflow_views._severity_levels", return_value=[])
    @patch("cya.checklists.models.Vehicle.objects")
    @patch("cya.deficiencies.models.DeficiencyProjection.objects")
    def test_problem_list_only_queries_vehicle_owned_rows(
        self, projections, vehicles, _levels, filters, paginated, _render, _reverse
    ):
        rows = MagicMock()
        rows.order_by.return_value = rows
        projections.filter.return_value.select_related.return_value = rows
        filters.return_value = (rows, {"filter_query": "", "filter_submitted": False})
        paginated.return_value = {"rows": [], "total": 0}
        vehicles.filter.return_value.order_by.return_value.__getitem__.return_value = []
        user = SimpleNamespace(organization_id="agency-id", pk="user-id")
        request = SimpleNamespace()

        with patch("cya.inspections.workflow_views.permitted", return_value=False):
            undecorated(workflow_views.deficiencies)(request, user)

        projections.filter.assert_called_once_with(
            organization_id="agency-id", deficiency__vehicle_id__isnull=False
        )

    @patch("cya.deficiencies.models.Deficiency.objects")
    def test_problem_detail_only_queries_vehicle_owned_rows(self, deficiencies):
        deficiencies.filter.return_value.select_related.return_value.first.return_value = None
        user = SimpleNamespace(organization_id="agency-id")
        request = SimpleNamespace()
        problem_id = "07a1fcad-2710-4dc2-9a2a-45a3579e8301"

        with self.assertRaises(Http404):
            undecorated(workflow_views.deficiency)(request, user, problem_id)

        deficiencies.filter.assert_called_once_with(
            organization_id="agency-id", pk=problem_id, vehicle_id__isnull=False
        )

    @patch("cya.deficiencies.models.Deficiency.objects")
    def test_verification_lookup_only_queries_vehicle_owned_rows(self, deficiencies):
        deficiencies.filter.return_value.select_related.return_value.first.return_value = None
        user = SimpleNamespace(organization_id="agency-id")
        problem_id = "07a1fcad-2710-4dc2-9a2a-45a3579e8301"

        with self.assertRaises(Http404):
            workflow_views._verification_deficiency(user, problem_id)

        deficiencies.filter.assert_called_once_with(
            organization_id="agency-id", pk=problem_id, vehicle_id__isnull=False
        )
