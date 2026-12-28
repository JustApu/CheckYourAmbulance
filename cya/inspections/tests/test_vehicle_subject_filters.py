from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.http import Http404
from django.test import SimpleTestCase

from cya.inspections import search_views, views, workflow_views


def undecorated(view):
    while hasattr(view, "__wrapped__"):
        view = view.__wrapped__
    return view


class VehicleSubjectFilterTests(SimpleTestCase):
    @patch("cya.inspections.search_views._start_of", return_value="bound")
    @patch("cya.inspections.models.InspectionSession.objects")
    def test_session_search_only_keys_vehicle_sessions(self, sessions, _start_of):
        keys = MagicMock()
        keys.order_by.return_value.__getitem__.return_value = []
        sessions.filter.return_value.order_by.return_value.values_list.return_value = keys
        user = SimpleNamespace(organization_id="agency-id")
        values = {"status": "completed", "who": ""}
        chosen = {
            "first": date(2026, 6, 10),
            "last": date(2026, 6, 11),
            "vehicle": None,
            "checklist": None,
        }

        rows, bounded = search_views._candidates(user, "UTC", values, chosen)

        self.assertEqual(rows, [])
        self.assertFalse(bounded)
        sessions.filter.assert_called_once_with(
            organization_id="agency-id",
            vehicle_id__isnull=False,
            opened_at__gte="bound",
            opened_at__lt="bound",
        )

    @patch("cya.inspections.models.InspectionSession.objects")
    @patch("cya.inspections.views._authorized", return_value=(SimpleNamespace(), None))
    def test_session_page_only_resolves_vehicle_sessions(self, _authorized, sessions):
        sessions.select_related.return_value.filter.return_value.first.return_value = None
        request = SimpleNamespace()
        user = SimpleNamespace(organization_id="agency-id")
        session_id = "07a1fcad-2710-4dc2-9a2a-45a3579e8301"
        _authorized.return_value = (user, None)

        with self.assertRaises(Http404):
            undecorated(views.session)(request, session_id)

        sessions.select_related.return_value.filter.assert_called_once_with(
            organization_id="agency-id", pk=session_id, vehicle_id__isnull=False
        )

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
