"""The restocking panel on the problem page (SPEC 10.16 INT-1, INT-3, AC-55 item 1; issue #610).

The panel's content is covered by cya.inventory.tests.test_restocking; this covers when the
problem page shows it.
"""

from django.test import RequestFactory

from cya.inspections.workflow_views import deficiency as deficiency_page
from cya.inventory.tests.test_restocking import RestockingCase
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS


class ProblemPageRestockingTests(RestockingCase):
    def page(self, deficiency):
        request = RequestFactory().get(f"/problems/{deficiency.pk}/")
        request.cya_user = self.admin
        return deficiency_page(request, deficiency_id=str(deficiency.pk))

    def test_the_panel_appears_only_with_both_modules_and_a_mapped_item(self):
        deficiency = self.problem()
        # Both modules, but the item is not mapped: no panel.
        self.assertNotContains(self.page(deficiency), "Restocking")
        self.map()
        self.receive(self.shelf, 5)
        shown = self.page(deficiency)
        self.assertContains(shown, 'id="restocking-title"')
        self.assertContains(shown, "Start a linked withdrawal")
        # With Ambulance checks alone there is no stock panel, mapping or linked withdrawal.
        with self.only({VEHICLE_CHECKS}):
            hidden = self.page(deficiency)
        self.assertEqual(hidden.status_code, 200)
        self.assertNotContains(hidden, 'id="restocking-title"')
        self.assertNotContains(hidden, "Start a linked withdrawal")
        self.assertNotContains(hidden, "/inventory/withdrawals/new/")

    def test_a_problem_about_an_unmapped_item_shows_no_panel(self):
        self.map()
        unmapped = self.problem(item=self.suction)
        self.assertNotContains(self.page(unmapped), 'id="restocking-title"')

    def test_inventory_alone_has_no_problem_page(self):
        # The problem page is an Ambulance checks route (TEN-7): with Inventory alone it answers
        # 404 through the module middleware, so it never shows a panel. Here the view is called
        # directly, which the middleware would refuse; the panel is still not shown.
        self.map()
        deficiency = self.problem()
        with self.only({INVENTORY}):
            response = self.page(deficiency)
        self.assertNotContains(response, 'id="restocking-title"', status_code=response.status_code)
