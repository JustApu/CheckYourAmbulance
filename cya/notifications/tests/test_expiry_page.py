"""The Expiration warnings administration page (SPEC 18.0.0 EXW-4, §3.3; issue #609)."""

import re
from uuid import uuid4

from django.urls import reverse

from cya.core.expiry_warnings import (
    DEFAULT,
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
    default_days,
    effective_days,
)
from cya.core.models import ExpiryWarningSetting
from cya.inspections.tests.test_crew_ui import CrewUiCase
from cya.routing.modules import INVENTORY as MODULE_INVENTORY
from cya.routing.modules import VEHICLE_CHECKS as MODULE_VEHICLE_CHECKS
from cya.routing.modules import test_agency_modules
from cya.testing.installed import requires_module

TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class ExpiryWarningPageTests(CrewUiCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("expiry-warning-settings")
        self.admin_client, user = self.harness.sign_in("expiry-admin")
        self.grant(user, "ADMINISTRATOR")
        self.token = TOKEN.search(self.admin_client.get(self.url).content.decode()).group(1)

    def post(self, **fields):
        return self.admin_client.post(
            self.url,
            {"csrfmiddlewaretoken": self.token, "operation_id": str(uuid4()), **fields},
        )

    def test_only_administrators_open_the_page(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)  # a crew member
        page = self.admin_client.get(self.url)
        self.assertContains(page, "Agency default")
        self.assertContains(page, "Ambulance checks")
        self.assertContains(self.admin_client.get(reverse("administration")), "Expiration warnings")

    def test_saving_the_default_and_the_override(self):
        org = str(self.org.pk)
        saved = self.post(scope="default", days="7, 90 30")
        self.assertEqual(saved["Location"], self.url + "?saved=1")
        self.assertEqual(default_days(org), [90, 30, 7])
        self.assertContains(self.admin_client.get(saved["Location"]), 'value="90, 30, 7"')
        self.post(scope="vehicle_checks", source="own", days="14")
        self.assertEqual(effective_days(org, VEHICLE_CHECKS), [14])
        self.post(scope="vehicle_checks", source="default", days="14")
        self.assertEqual(effective_days(org, VEHICLE_CHECKS), [90, 30, 7])
        self.assertEqual(
            list(
                ExpiryWarningSetting.objects.order_by("scope", "revision").values_list(
                    "scope", "revision"
                )
            ),
            [(DEFAULT, 1), (VEHICLE_CHECKS, 1), (VEHICLE_CHECKS, 2)],
        )

    def test_invalid_input_is_refused_and_kept_in_the_form(self):
        for days in ("thirty", "0", "400", "7, 7", "1,2,3,4,5,6", "-7", "\u00b2", "7.5"):
            with self.subTest(days=days):
                response = self.post(scope="default", days=days)
                self.assertContains(response, "Nothing was changed.", status_code=400)
        self.assertContains(
            self.post(scope="nowhere", days="7"), "Nothing was changed.", status_code=400
        )
        self.assertFalse(ExpiryWarningSetting.objects.exists())

    @requires_module("inventory")
    def test_the_inventory_override_needs_the_inventory_module(self):
        """Issue #601: the Inventory scope is saved like the Ambulance one, only with Inventory."""
        org = str(self.org.pk)
        self.post(scope="default", days="30")
        with test_agency_modules({MODULE_VEHICLE_CHECKS}):
            self.assertNotContains(self.admin_client.get(self.url), "Save Inventory")
            refused = self.post(scope="inventory", source="own", days="10")
            self.assertContains(refused, "The agency does not have Inventory.", status_code=400)
        self.assertEqual(effective_days(org, INVENTORY), [30])
        with test_agency_modules({MODULE_VEHICLE_CHECKS, MODULE_INVENTORY}):
            self.assertContains(self.admin_client.get(self.url), "Save Inventory")
            self.post(scope="inventory", source="own", days="10, 60")
            self.assertEqual(effective_days(org, INVENTORY), [60, 10])
            self.assertEqual(effective_days(org, VEHICLE_CHECKS), [30])
            self.post(scope="inventory", source="default", days="")
            self.assertEqual(effective_days(org, INVENTORY), [30])

    @requires_module("equipment_maintenance")
    def test_a_maintenance_module_has_its_own_days_for_its_contracts(self):
        """SPEC 19.0.0 MAL-1."""
        org, module = str(self.org.pk), "equipment_maintenance"
        self.post(scope="default", days="30")
        with test_agency_modules({MODULE_VEHICLE_CHECKS}):
            self.assertContains(
                self.post(scope=module, source="own", days="10"),
                "The agency does not have Equipment maintenance.",
                status_code=400,
            )
        with test_agency_modules({MODULE_VEHICLE_CHECKS, module}):
            self.assertNotContains(self.admin_client.get(self.url), "Save Vehicle maintenance")
            wrong = self.post(scope=module, source="own", days="soon")
            self.assertContains(wrong, 'value="soon"', count=1, status_code=400)
            self.assertContains(wrong, 'days-hint expiry-errors"', count=1, status_code=400)
            self.post(scope=module, source="own", days="60")
            self.assertEqual(effective_days(org, EQUIPMENT_MAINTENANCE), [60])
            self.assertEqual(effective_days(org, VEHICLE_CHECKS), [30])
