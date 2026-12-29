from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from cya.deficiencies.overdue import candidates
from cya.deficiencies.transitions import ACTIVE_STATUSES


class OverdueSubjectFilterTests(SimpleTestCase):
    @patch("cya.deficiencies.models.DeficiencyProjection.all_subjects")
    def test_each_overdue_pass_selects_one_kind_of_problem(self, problems):
        rows, annotated = MagicMock(), MagicMock()
        problems.filter.return_value = rows
        rows.annotate.return_value = annotated
        annotated.filter.return_value = "candidates"
        now = object()

        # Exactly one of the two subjects is always set, so no asset means a vehicle.
        for values, without_asset in (({}, True), ({"about_asset": True}, False)):
            with self.subTest(values=values):
                self.assertEqual(candidates("agency-id", now, **values), "candidates")
                problems.filter.assert_called_with(
                    organization_id="agency-id",
                    deficiency__asset_id__isnull=without_asset,
                    status__in=ACTIVE_STATUSES,
                )
                annotated.filter.assert_called_with(governing__lt=now)
