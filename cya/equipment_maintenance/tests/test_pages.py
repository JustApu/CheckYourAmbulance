from unittest.mock import patch

from django.test import RequestFactory

from cya.equipment_maintenance import asset_pages
from cya.maintenance.tests.test_grants import GrantCase
from cya.routing.modules import EQUIPMENT_MAINTENANCE, test_agency_modules


class EquipmentAssetPageTests(GrantCase):
    def test_asset_list_caps_a_large_offset(self):
        request = RequestFactory().get(
            "/equipment-maintenance/assets/", {"offset": "999999999999999999999999"}
        )
        request.cya_user = self.admin

        with (
            test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)),
            test_agency_modules({EQUIPMENT_MAINTENANCE}),
            patch.object(asset_pages.assets, "asset_options", return_value=[]) as options,
        ):
            response = asset_pages.asset_list(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(options.call_args.kwargs["offset"], 1_000_000)
