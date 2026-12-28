from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from cya.vehicle_checks import facade


class VehicleProblemSubjectFilterTests(SimpleTestCase):
    @patch("cya.vehicle_checks.facade.module_is_subscribed", return_value=True)
    @patch("cya.deficiencies.models.DeficiencyProjection.objects")
    def test_explicit_problem_ids_still_select_only_vehicle_problems(self, objects, _subscribed):
        rows = MagicMock()
        rows.filter.return_value = rows
        rows.select_related.return_value.order_by.return_value = []
        objects.filter.return_value = rows

        self.assertEqual(
            facade.vehicle_problems("agency-id", problem_ids=["problem-id"]), []
        )

        objects.filter.assert_called_once_with(
            organization_id="agency-id", deficiency__vehicle_id__isnull=False
        )
        rows.filter.assert_called_once_with(deficiency_id__in={"problem-id"})
