"""The supplier directory for an agency without Inventory (SPEC 19.0.0 MNT-9, issue #805)."""

import uuid

from django.test import override_settings

from cya.authorization.inventory_bootstrap import bootstrap_supplier_access
from cya.core.models import AuditEvent
from cya.maintenance.tests.test_grants import GrantCase
from cya.maintenance.vendors import service_vendors
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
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

    def add(self, client, name="Synthetic Garage", path=SUPPLIERS, **values):
        token = client.cookies["csrftoken"].value
        return client.post(
            path,
            {
                "csrfmiddlewaretoken": token,
                "operation_id": str(uuid.uuid4()),
                "name": name,
                **values,
            },
        )

    def marked(self):
        return bool(service_vendors(str(self.org.pk)))

    def test_the_service_vendor_box_marks_and_unmarks(self):
        client = self.harness.sign_in("admin")[0]
        shown = {"service_vendor_shown": "1"}
        path = self.add(client, service_vendor="1", **shown)["Location"].partition("?")[0]
        self.assertTrue(self.marked())
        self.assertContains(client.get(SUPPLIERS), "service vendor</td>")
        self.assertContains(client.get(path), "<dt>Service vendor</dt><dd>Yes</dd>")

        def update(revision, **values):
            response = self.add(client, path=path, action="update", revision=revision, **values)
            return response.status_code, self.marked()

        # Without the box the mark stays; with the box unticked it goes.
        self.assertEqual(update(1, phone="555-0100"), (302, True))
        for bad in (
            {"service_vendor": "1"},
            {"service_vendor": "0", **shown},
            {"service_vendor": ["1", "1"], **shown},
            {"service_vendor_shown": "yes"},
            {"service_vendor_shown": ""},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(update(2, phone="555-0100", **bad), (409, True))
        self.assertEqual(self.add(client, "Other", service_vendor="1").status_code, 409)
        refused = AuditEvent.objects.filter(
            outcome="FAILED", reason_code="INVALID_SUPPLIER_SERVICE_VENDOR"
        )
        self.assertEqual(
            sorted(refused.values_list("action", flat=True)),
            ["SUPPLIER_CREATE"] + ["SUPPLIER_UPDATE"] * 5,
        )
        self.assertEqual(update(2, phone="555-0100", **shown), (302, False))
        self.assertContains(client.get(path), "<dt>Service vendor</dt><dd>No</dd>")

    def test_anyone_in_maintenance_sees_a_vendors_contact_details_and_no_more(self):
        # MAZ-5: the account number and the notes stay with catalog management.
        admin = self.harness.sign_in("admin")[0]
        values = {
            "service_vendor_shown": "1",
            "service_vendor": "1",
            "contact_person": "Synthetic Mechanic",
            "phone": "555-0101",
            "email": "shop@example.test",
            "address": "2 Example Way",
            "website": "https://shop.example.test",
            "account_number": "ACCT-HIDDEN",
            "notes": "Hidden note",
        }
        path = self.add(admin, **values)["Location"].partition("?")[0]
        self.add(admin, "Goods only", phone="555-0102")
        reader = self.harness.sign_in("supervisor")[0]
        for page in ("/vehicle-maintenance/vendors/", "/equipment-maintenance/vendors/"):
            with self.subTest(page=page):
                shown = reader.get(page)
                for text in ("Synthetic Garage", *list(values.values())[2:7]):
                    self.assertContains(shown, text)
                for text in ("ACCT-HIDDEN", "Hidden note", "Goods only", path, SUPPLIERS):
                    self.assertNotContains(shown, text)
                self.assertContains(admin.get(page), path)
                self.assertNotContains(admin.get(page), "ACCT-HIDDEN")
                self.assertEqual(admin.post(page).status_code, 403)
        # An inactive vendor stays listed and says so.
        self.assertNotContains(reader.get("/vehicle-maintenance/vendors/"), "Inactive")
        self.add(admin, path=path, action="set_active", revision=1, active="0")
        self.assertContains(reader.get("/vehicle-maintenance/vendors/"), "Inactive")
        # Each module's page is that module's: 404 without it.
        only = {INVENTORY}
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            for page in ("/vehicle-maintenance/vendors/", "/equipment-maintenance/vendors/"):
                self.assertEqual(reader.get(page).status_code, 404)

    def test_the_box_is_absent_without_a_maintenance_module(self):
        client = self.harness.sign_in("admin")[0]
        path = self.add(client)["Location"]
        only = {INVENTORY}
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            for page in (client.get(SUPPLIERS), client.get(path)):
                self.assertContains(page, "Synthetic Garage")
                self.assertNotContains(page, "ervice vendor</")
                self.assertNotContains(page, "service_vendor_shown")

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
