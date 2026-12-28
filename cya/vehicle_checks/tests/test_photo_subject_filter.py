from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from cya.deficiencies.photos_api import _parent


class PhotoSubjectFilterTests(SimpleTestCase):
    @patch("cya.deficiencies.models.Deficiency.objects")
    def test_vehicle_photo_api_only_resolves_vehicle_owned_problems(self, deficiencies):
        deficiencies.filter.return_value.first.return_value = None
        user = SimpleNamespace(organization_id="agency-id")
        problem_id = "07a1fcad-2710-4dc2-9a2a-45a3579e8301"

        self.assertIsNone(_parent(user, problem_id))

        deficiencies.filter.assert_called_once_with(
            organization_id="agency-id", pk=problem_id, vehicle_id__isnull=False
        )
