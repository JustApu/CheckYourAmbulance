from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from cya.deficiencies.overdue import candidates
from cya.deficiencies.transitions import ACTIVE_STATUSES


class OverdueSubjectFilterTests(SimpleTestCase):
    @patch("cya.deficiencies.models.DeficiencyProjection.objects")
    def test_vehicle_overdue_job_only_selects_vehicle_problems(self, objects):
        rows, annotated = MagicMock(), MagicMock()
        objects.filter.return_value = rows
        rows.annotate.return_value = annotated
        annotated.filter.return_value = "vehicle candidates"
        now = object()

        self.assertEqual(candidates("agency-id", now), "vehicle candidates")

        objects.filter.assert_called_once_with(
            organization_id="agency-id",
            deficiency__vehicle_id__isnull=False,
            status__in=ACTIVE_STATUSES,
        )
        rows.annotate.assert_called_once()
        annotated.filter.assert_called_once_with(governing__lt=now)
