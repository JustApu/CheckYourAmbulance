"""TEN-7 module visibility and server refusal (issue #367)."""

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from cya.routing.context import no_agency, use_agency
from cya.routing.modules import VEHICLE_CHECKLIST, module_is_subscribed, require_module
from cya.testing.agency import TEST_AGENCY_ID, TEST_SELECTION


class ModuleAvailabilityTests(SimpleTestCase):
    def test_the_vehicle_checklist_is_always_subscribed_for_the_selected_agency(self):
        with use_agency(TEST_AGENCY_ID, TEST_SELECTION.database_name):
            self.assertTrue(module_is_subscribed(VEHICLE_CHECKLIST))

    def test_an_unavailable_module_is_hidden_by_the_server(self):
        @require_module("inventory")
        def inventory_view(request):
            return HttpResponse("inventory")

        with use_agency(TEST_AGENCY_ID, TEST_SELECTION.database_name):
            response = inventory_view(RequestFactory().get("/inventory/"))

        self.assertEqual(response.status_code, 404)

    def test_a_module_route_fails_closed_without_an_agency(self):
        @require_module(VEHICLE_CHECKLIST)
        def checklist_view(request):
            return HttpResponse("checklist")

        with no_agency():
            response = checklist_view(RequestFactory().get("/checklist/"))
        self.assertEqual(response.status_code, 404)
