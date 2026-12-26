"""The supplier directory for an agency without Inventory (SPEC 19.0.0 MNT-9, issue #805)."""

import uuid

from django.test import override_settings

from cya.authorization.inventory_bootstrap import bootstrap_supplier_access
from cya.core.models import AuditEvent
from cya.maintenance.tests.test_grants import GrantCase
from cya.routing.modules import VEHICLE_CHECKS, test_agency_modules
from cya.testing.installed import requires_full_install
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

SUPPLIERS = "/inventory/suppliers/"


@requires_full_install
@override_settings(**real_collaborator_settings())
class SupplierDirectoryTests(GrantCase):
    def setUp(self):
        super().setUp()
        bootstrap_supplier_access(str(self.org.pk))
        self.harness = RoleHttpHarness(organization=self.org)

    def add(self, client, name="Synthetic Garage"):
        token = client.cookies["csrftoken"].value
        return client.post(
            SUPPLIERS,
            {"csrfmiddlewaretoken": token, "operation_id": str(uuid.uuid4()), "name": name},
        )

    def test_the_directory_works_and_shows_nothing_of_inventory(self):
        client = self.harness.sign_in("admin")[0]
        created = self.add(client)
        self.assertEqual(created.status_code, 302)
        page = client.get(created["Location"])
        self.assertContains(page, "Synthetic Garage")
        self.assertNotContains(page, "Catalog items from this supplier")
        self.assertContains(client.get(SUPPLIERS), "Synthetic Garage")
        # The rest of Inventory stays closed.
        for path in ("/inventory/", "/inventory/catalog/"):
            with self.subTest(path=path):
                self.assertEqual(client.get(path).status_code, 404)

    def test_a_role_without_the_catalog_grant_is_refused(self):
        client = self.harness.sign_in("supervisor")[0]
        for refused in (client.get(SUPPLIERS), self.add(client)):
            self.assertContains(refused, "Not permitted", status_code=403)
        self.assertFalse(AuditEvent.objects.filter(action="SUPPLIER_CREATE").exists())

    def test_ambulance_checks_alone_has_no_directory(self):
        client = self.harness.sign_in("admin")[0]
        only = {VEHICLE_CHECKS}
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            self.assertEqual(client.get(SUPPLIERS).status_code, 404)
            self.assertEqual(self.add(client).status_code, 404)
