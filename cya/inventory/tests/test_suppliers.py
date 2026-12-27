"""Shared supplier directory and an item's suppliers (SPEC 10.6 CAT-8; issues #582, #675)."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import suppliers
from cya.inventory.catalog_views import catalog_item as catalog_item_page
from cya.inventory.commands import create_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import CatalogEvent, CatalogSupplierItem, Supplier, SupplierEvent
from cya.inventory.supplier_views import supplier_detail, supplier_list
from cya.inventory.tests.test_catalog import CatalogCase
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.agency_case import ids, other_agency

ACME = {
    "name": "Synthetic Medical Supply",
    "supplier_type": "Distributor",
    "contact_person": "Synthetic Contact",
    "email": "orders@example.test",
    "phone": "555-0100",
    "address": "1 Example Way\nSample Town",
    "website": "https://supplier.example.test",
    "account_number": "ACCT-1",
    "notes": "Synthetic notes",
}

# The columns of a raw supplier insert: id, agency, name, name_key, active and revision; the
# optional fields are empty.
INSERT = (
    "INSERT INTO supplier (id, organization_id, name, name_key, supplier_type, contact_person,"
    " email, phone, address, website, account_number, notes, active, revision)"
    " VALUES (%s, %s, %s, %s, '', '', '', '', '', '', '', '', %s, %s)"
)


def foreign_supplier(name=ACME["name"]):
    """A supplier another agency added with its own create command (the database refuses a raw
    insert); catalog access and the selected agency's modules are not what these tests are about,
    so both checks are skipped. Returns (organization, supplier)."""
    other, user = other_agency()
    with (
        test_agency_modules({INVENTORY}, agency_id=str(other.pk)),
        mock.patch("cya.routing.modules.available", return_value=True),
        mock.patch.object(suppliers, "_require_catalog"),
    ):
        body = suppliers.create_supplier(
            values={**ACME, "name": name},
            organization_id=str(other.pk),
            actor_id=str(user.pk),
            **ids(),
        ).body
    return other, Supplier.objects.get(pk=body["supplier_id"])


class SupplierCommandTests(CatalogCase):
    subscribed = frozenset({INVENTORY})

    def modules(self, *names):
        """Give the agency only these modules for the rest of the test."""
        self.subscribed = frozenset(names)
        self.enterContext(test_agency_modules(self.subscribed, agency_id=str(self.org.pk)))

    def invoke(self, command, actor=None, **kwargs):
        with test_agency_modules(self.subscribed):
            return command(**kwargs, **self.context(actor or self.admin))

    def create(self, actor=None, **overrides):
        return self.invoke(suppliers.create_supplier, actor, values={**ACME, **overrides}).body[
            "supplier_id"
        ]

    def test_suppliers_keep_complete_history_and_are_never_deleted(self):
        supplier_id = self.create()
        self.invoke(
            suppliers.update_supplier,
            supplier_id=supplier_id,
            revision=1,
            values={**ACME, "phone": "555-0199"},
        )
        self.invoke(
            suppliers.set_supplier_active, supplier_id=supplier_id, revision=2, active=False
        )

        row = Supplier.objects.get(pk=supplier_id)
        self.assertEqual((row.phone, row.active, row.revision), ("555-0199", False, 3))
        events = list(SupplierEvent.objects.filter(supplier=row).order_by("sequence"))
        self.assertEqual(
            [event.event_type for event in events], ["CREATED", "UPDATED", "DEACTIVATED"]
        )
        self.assertEqual(events[0].snapshot["address"], "1 Example Way\nSample Town")
        self.assertEqual(events[1].snapshot["phone"], "555-0199")
        self.assertEqual(events[0].command.command_type, "SUPPLIER_CREATE")
        audit = AuditEvent.objects.get(command=events[0].command, outcome="SUCCEEDED")
        self.assertEqual((audit.target_type, str(audit.target_id)), ("SUPPLIER", supplier_id))

        with self.assertRaises(DatabaseError):
            SupplierEvent.objects.filter(pk=events[0].pk).update(event_type="UPDATED")
        with connection.cursor() as cursor, self.assertRaises(DatabaseError):
            cursor.execute("DELETE FROM supplier WHERE id=%s", [supplier_id])
        self.assertTrue(Supplier.objects.filter(pk=supplier_id).exists())

    def test_only_a_name_is_required_and_names_are_unique_in_the_agency(self):
        supplier_id = self.create(
            name="  Minimal   Supplier ",
            supplier_type="",
            contact_person="",
            email="",
            phone="",
            address="",
            website="",
            account_number="",
            notes="",
        )
        self.assertEqual(Supplier.objects.get(pk=supplier_id).name, "Minimal Supplier")
        self.assertEqual(
            self.refusal(suppliers.create_supplier, values={"name": "minimal supplier"}),
            "SUPPLIER_NAME_EXISTS",
        )

    def test_accents_distinguish_names_but_composition_does_not(self):
        # The key compares bytes, not the connection's accent-insensitive collation.
        plain = self.create(name="Cafe Supply")
        composed = self.create(name="Café Supply")
        self.assertNotEqual(plain, composed)
        self.assertEqual(Supplier.objects.get(pk=composed).name_key, "café supply")
        # The same name typed with a decomposed accent is the same supplier.
        self.assertEqual(
            self.refusal(suppliers.create_supplier, values={"name": "CAFÉ supply"}),
            "SUPPLIER_NAME_EXISTS",
        )
        self.assertEqual(
            self.refusal(
                suppliers.update_supplier,
                supplier_id=plain,
                revision=1,
                values={"name": "Café Supply"},
            ),
            "SUPPLIER_NAME_EXISTS",
        )

    def test_a_name_that_lengthens_when_case_folded_still_fits_its_key(self):
        # \u00df folds to "ss", and \u0390 to three characters: the key outgrows the name.
        for name in ("\u00df" * 200, "\u0390" * 200):
            supplier_id = self.create(name=name)
            self.assertEqual(
                len(Supplier.objects.get(pk=supplier_id).name_key),
                len(name) * (2 if name[0] == "\u00df" else 3),
            )
        self.assertEqual(
            self.refusal(suppliers.create_supplier, values={"name": "\u00df" * 200}),
            "SUPPLIER_NAME_EXISTS",
        )

    def test_invalid_input_is_refused_with_a_reason(self):
        for change, reason in (
            ({"name": " "}, "INVALID_SUPPLIER_NAME"),
            ({"name": "x" * 201}, "INVALID_SUPPLIER_NAME"),
            ({"email": "not-an-email"}, "INVALID_SUPPLIER_EMAIL"),
            ({"website": "javascript:alert(1)"}, "INVALID_SUPPLIER_WEBSITE"),
            ({"phone": "1\n2"}, "INVALID_SUPPLIER_PHONE"),
            ({"notes": "x" * 2001}, "INVALID_SUPPLIER_NOTES"),
        ):
            with self.subTest(change=change):
                self.assertEqual(
                    self.refusal(suppliers.create_supplier, values={**ACME, **change}), reason
                )
        self.assertEqual(
            self.refusal(suppliers.create_supplier, values={**ACME, "fax": "1"}),
            "INVALID_SUPPLIER",
        )
        self.assertFalse(Supplier.objects.exists())

    def test_stale_revisions_and_empty_changes_are_refused(self):
        supplier_id = self.create()
        self.invoke(
            suppliers.update_supplier,
            supplier_id=supplier_id,
            revision=1,
            values={**ACME, "notes": "Changed"},
        )
        self.assertEqual(
            self.refusal(
                suppliers.update_supplier,
                supplier_id=supplier_id,
                revision=1,
                values={**ACME, "notes": "Again"},
            ),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(
                suppliers.update_supplier,
                supplier_id=supplier_id,
                revision=2,
                values={**ACME, "notes": "Changed"},
            ),
            "NO_CHANGE",
        )

    def test_the_mark_can_be_named_only_while_a_maintenance_module_is_on(self):
        # AC-57(3). A mark set before the module went off stays (MNT-11).
        for on in ({INVENTORY, EQUIPMENT_MAINTENANCE}, {EQUIPMENT_MAINTENANCE}):
            self.modules(*on)
            with self.subTest(on=on):
                name = " ".join(sorted(on))
                row = Supplier.objects.get(pk=self.create(name=name, service_vendor=True))
                self.assertTrue(row.service_vendor)
        self.modules(INVENTORY, VEHICLE_MAINTENANCE)
        supplier_id = self.create(service_vendor=True)
        self.modules(INVENTORY)
        for mark in (True, False):
            values = {**ACME, "service_vendor": mark}
            self.assertEqual(
                self.refusal(suppliers.create_supplier, values={**values, "name": "Garage"}),
                "INVALID_SUPPLIER",
            )
            self.assertEqual(
                self.refusal(
                    suppliers.update_supplier, supplier_id=supplier_id, revision=1, values=values
                ),
                "INVALID_SUPPLIER",
            )
        self.invoke(
            suppliers.update_supplier,
            supplier_id=supplier_id,
            revision=1,
            values={**ACME, "phone": "555-0199"},
        )
        row = Supplier.objects.get(pk=supplier_id)
        self.assertEqual((row.service_vendor, row.revision), (True, 2))

    def test_the_service_vendor_mark_is_kept_until_a_change_names_it(self):
        self.modules(INVENTORY, VEHICLE_MAINTENANCE)
        # MVN-1, issue #809: imports and the receiving page's form do not know the mark.
        supplier_id = self.create()
        change = {"supplier_id": supplier_id}

        def update(revision, **values):
            self.invoke(
                suppliers.update_supplier, revision=revision, values={**ACME, **values}, **change
            )
            return Supplier.objects.get(pk=supplier_id).service_vendor

        self.assertFalse(Supplier.objects.get(pk=supplier_id).service_vendor)
        self.assertTrue(update(1, service_vendor=True))
        self.assertTrue(update(2, phone="555-0111"))
        self.invoke(suppliers.set_supplier_active, revision=3, active=False, **change)
        self.invoke(suppliers.set_supplier_active, revision=4, active=True, **change)
        self.assertEqual(
            self.refusal(
                suppliers.update_supplier,
                revision=5,
                values={**ACME, "phone": "555-0111", "service_vendor": True},
                **change,
            ),
            "NO_CHANGE",
        )
        self.assertFalse(update(5, service_vendor=False))
        marks = SupplierEvent.objects.filter(supplier_id=supplier_id).order_by("sequence")
        self.assertEqual(
            [event.snapshot["service_vendor"] for event in marks],
            [False, True, True, True, True, False],
        )
        self.assertTrue(
            Supplier.objects.get(pk=self.create(name="Garage", service_vendor=True)).service_vendor
        )

    def test_a_malformed_service_vendor_mark_is_refused(self):
        self.modules(INVENTORY, VEHICLE_MAINTENANCE)
        for value in (None, "1", 1, "", []):
            with self.subTest(value=value):
                self.assertEqual(
                    self.refusal(
                        suppliers.create_supplier, values={**ACME, "service_vendor": value}
                    ),
                    "INVALID_SUPPLIER_SERVICE_VENDOR",
                )
        self.assertFalse(Supplier.objects.exists())

    def test_the_database_refuses_a_mark_its_event_does_not_record(self):
        # An event that says something else about the mark than the row does.
        self.modules(INVENTORY, VEHICLE_MAINTENANCE)
        supplier_id = self.create()
        wrong = suppliers.snapshot
        with (
            mock.patch.object(
                suppliers, "snapshot", lambda row: {**wrong(row), "service_vendor": False}
            ),
            self.assertRaises(DatabaseError),
        ):
            self.invoke(
                suppliers.update_supplier,
                supplier_id=supplier_id,
                revision=1,
                values={**ACME, "service_vendor": True},
            )
        self.assertFalse(Supplier.objects.get(pk=supplier_id).service_vendor)

    def test_managing_suppliers_needs_the_agency_root_catalog_grant(self):
        with self.assertRaises(CommandDenied):
            self.create(actor=self.supervisor)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="SUPPLIER_CREATE", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="catalog",
                location_id=None,
                effect="ALLOW",
                **self.context(self.admin),
            )
        supplier_id = self.create(actor=self.supervisor)
        self.invoke(
            suppliers.set_supplier_active,
            self.supervisor,
            supplier_id=supplier_id,
            revision=1,
            active=False,
        )

    def test_only_catalog_management_adds_a_supplier(self):
        # CAT-8, owner decision 2026-12-16 (issue #670): manage stock never adds a supplier.
        with test_agency_modules({INVENTORY}):
            dock = create_location(name="Receiving dock", **self.context(self.admin)).body[
                "location_id"
            ]
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="manage_stock",
                location_id=dock,
                effect="ALLOW",
                **self.context(self.admin),
            )
        with self.assertRaises(CommandDenied):
            self.create(actor=self.supervisor, name="Dock supplier")
        # The old receiving-location argument opens no path: it is still refused.
        with self.assertRaises(CommandDenied):
            self.invoke(
                suppliers.create_supplier,
                self.supervisor,
                values={**ACME, "name": "Dock supplier"},
                receiving_location_id=dock,
            )
        self.assertFalse(Supplier.objects.filter(name="Dock supplier").exists())
        self.assertFalse(hasattr(suppliers, "receiving_may_add_suppliers"))
        self.assertTrue(
            AuditEvent.objects.filter(
                action="SUPPLIER_CREATE", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        # A catalog manager adds one, with no receiving flag recorded.
        self.create(name="Catalog supplier")
        audit = AuditEvent.objects.get(action="SUPPLIER_CREATE", outcome="SUCCEEDED")
        self.assertNotIn("while_receiving", audit.new_snapshot["values"])

    def test_supplier_commands_are_refused_without_inventory(self):
        with test_agency_modules(set()):
            with self.assertRaises(CommandDenied):
                suppliers.create_supplier(values=ACME, **self.context(self.admin))
        self.assertFalse(Supplier.objects.exists())

    def test_another_agencys_supplier_is_not_found_and_names_are_per_agency(self):
        _other, foreign = foreign_supplier()
        self.create()
        self.assertEqual(
            self.refusal(
                suppliers.update_supplier,
                supplier_id=str(foreign.pk),
                revision=1,
                values={**ACME, "notes": "Changed"},
            ),
            "SUPPLIER_NOT_FOUND",
        )

    def test_concurrent_creates_with_one_name_have_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")

        def create(actor):
            try:
                return self.create(actor=actor)
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, str) for result in results), 1)
        self.assertEqual(Supplier.objects.count(), 1)


class SupplierPageTests(CatalogCase):
    def call(self, view, user, method="get", data=None, path="/inventory/suppliers/", **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_list_create_edit_and_history(self):
        response = self.call(supplier_list, self.admin, "post", ACME)
        supplier = Supplier.objects.get()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"/inventory/suppliers/{supplier.pk}/?saved=1")
        self.assertContains(
            self.call(supplier_list, self.admin, "post", ACME),
            "Another supplier already has that name.",
            status_code=409,
        )
        path = f"/inventory/suppliers/{supplier.pk}/"
        self.call(
            supplier_detail,
            self.admin,
            "post",
            {"action": "set_active", "revision": "1", "active": "0"},
            path=path,
            supplier_id=str(supplier.pk),
        )
        self.assertNotContains(self.call(supplier_list, self.admin), ACME["name"])
        self.assertContains(
            self.call(supplier_list, self.admin, data={"inactive": "1", "q": "distributor"}),
            ACME["name"],
        )
        page = self.call(supplier_detail, self.admin, path=path, supplier_id=str(supplier.pk))
        self.assertContains(page, "Supplier made inactive")
        self.assertContains(page, "Make supplier active")
        # The history shows the recorded fields, not the derived matching key (#675).
        self.assertContains(page, "<dd>Distributor</dd>", html=False)
        self.assertNotContains(page, "Name key")

    def test_a_missing_or_malformed_active_state_is_a_bad_request(self):
        self.call(supplier_list, self.admin, "post", ACME)
        supplier = Supplier.objects.get()
        path = f"/inventory/suppliers/{supplier.pk}/"
        for data in (
            {"action": "set_active", "revision": "1"},
            {"action": "set_active", "revision": "1", "active": "no"},
            {"action": "unknown", "revision": "1", "active": "0"},
        ):
            with self.subTest(data=data):
                response = self.call(
                    supplier_detail,
                    self.admin,
                    "post",
                    data,
                    path=path,
                    supplier_id=str(supplier.pk),
                )
                self.assertEqual(response.status_code, 400)
        supplier.refresh_from_db()
        self.assertEqual((supplier.active, supplier.revision), (True, 1))

    def test_supplier_history_shows_recorded_values_and_reaches_older_changes(self):
        self.call(supplier_list, self.admin, "post", {**ACME, "phone": "555-0101"})
        supplier = Supplier.objects.get()
        sid = str(supplier.pk)
        self.invoke(
            suppliers.update_supplier,
            supplier_id=sid,
            revision=1,
            values={**ACME, "phone": "555-0102"},
        )
        path = f"/inventory/suppliers/{sid}/"
        page = self.call(supplier_detail, self.admin, path=path, supplier_id=sid)
        self.assertContains(page, "<dd>555-0101</dd>", html=False)
        self.assertNotContains(page, "Older changes")
        revision = 2
        for _ in range(25):
            for active in (False, True):
                self.invoke(
                    suppliers.set_supplier_active, supplier_id=sid, revision=revision, active=active
                )
                revision += 1
        page = self.call(supplier_detail, self.admin, path=path, supplier_id=sid)
        self.assertNotContains(page, "Supplier added")
        self.assertContains(page, "?history=50#supplier-history-heading")
        older = self.call(
            supplier_detail, self.admin, data={"history": "50"}, path=path, supplier_id=sid
        )
        self.assertContains(older, "Supplier added")
        self.assertContains(older, "<dd>555-0101</dd>", html=False)
        self.assertNotContains(older, "Older changes")

    def test_pages_without_the_grant_are_denied_and_audited(self):
        self.assertEqual(self.call(supplier_list, self.crew).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="MANAGE_INVENTORY_SUPPLIERS", outcome="DENIED", actor_user=self.crew
            ).exists()
        )

    def test_another_agencys_supplier_page_is_not_found(self):
        _other, foreign = foreign_supplier("Other")
        with self.assertRaises(Http404):
            self.call(
                supplier_detail,
                self.admin,
                path=f"/inventory/suppliers/{foreign.pk}/",
                supplier_id=str(foreign.pk),
            )


class SupplierItemTests(CatalogCase):
    """An item's suppliers: the non-price catalog_supplier_item link (CAT-8)."""

    def supplier(self, name="Synthetic Medical Supply", active=True):
        supplier_id = self.invoke(suppliers.create_supplier, values={**ACME, "name": name}).body[
            "supplier_id"
        ]
        if not active:
            self.invoke(
                suppliers.set_supplier_active, supplier_id=supplier_id, revision=1, active=False
            )
        return supplier_id

    def link(self, item_id, supplier_id, actor=None, **kwargs):
        return self.invoke(
            suppliers.add_supplier_item, actor, item_id=item_id, supplier_id=supplier_id, **kwargs
        ).body["supplier_item_id"]

    def test_the_database_links_only_an_active_supplier(self):
        item_id = self.create_item()
        inactive = Supplier.objects.get(pk=self.supplier(name="Synthetic inactive", active=False))
        active_id = self.supplier()
        # A direct insert naming an inactive supplier is refused, as the command refuses it.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            CatalogSupplierItem.objects.create(
                organization=self.org, item_id=item_id, supplier=inactive
            )
        link_id = self.link(item_id, active_id)
        self.invoke(
            suppliers.set_supplier_item_active,
            item_id=item_id,
            supplier_item_id=link_id,
            revision=1,
            active=False,
        )
        self.invoke(suppliers.set_supplier_active, supplier_id=active_id, revision=1, active=False)
        # Nor can a link be made active again directly while its supplier is inactive.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            CatalogSupplierItem.objects.filter(pk=link_id).update(active=True)
        self.assertFalse(CatalogSupplierItem.objects.get(pk=link_id).active)
        # Other edits of a link to an inactive supplier are still allowed.
        CatalogSupplierItem.objects.filter(pk=link_id).update(supplier_item_code="SMS-9")
        self.invoke(suppliers.set_supplier_active, supplier_id=active_id, revision=2, active=True)
        CatalogSupplierItem.objects.filter(pk=link_id).update(active=True)

    def test_item_suppliers_keep_history_and_are_never_deleted(self):
        item_id = self.create_item()
        medium = self.add_variant(item_id, "GLV-1-M", {"Size": "M"})
        supplier_id = self.supplier()
        link_id = self.link(item_id, supplier_id, supplier_item_code="SMS-100")
        variant_link = self.link(item_id, supplier_id, variant_id=medium, supplier_item_code="M")
        self.invoke(
            suppliers.update_supplier_item,
            item_id=item_id,
            supplier_item_id=link_id,
            revision=1,
            supplier_item_code="SMS-101",
        )
        self.invoke(
            suppliers.set_supplier_item_active,
            item_id=item_id,
            supplier_item_id=link_id,
            revision=2,
            active=False,
        )

        row = CatalogSupplierItem.objects.get(pk=link_id)
        self.assertEqual((row.supplier_item_code, row.active, row.revision), ("SMS-101", False, 3))
        self.assertEqual(CatalogSupplierItem.objects.get(pk=variant_link).variant_key, medium)
        events = list(
            CatalogEvent.objects.filter(item_id=item_id, supplier_item__isnull=False).order_by(
                "sequence"
            )
        )
        self.assertEqual(
            [event.event_type for event in events],
            ["SOURCE_ADDED", "SOURCE_ADDED", "SOURCE_UPDATED", "SOURCE_DEACTIVATED"],
        )
        self.assertEqual(str(events[1].variant_id), medium)
        self.assertEqual(events[2].snapshot["supplier_item_code"], "SMS-101")
        self.assertNotIn("price", json.dumps(events[0].snapshot))
        audit = AuditEvent.objects.get(command=events[0].command, outcome="SUCCEEDED")
        self.assertEqual((audit.target_type, str(audit.target_id)), ("CATALOG_ITEM", item_id))

        with connection.cursor() as cursor, self.assertRaises(DatabaseError):
            cursor.execute("DELETE FROM catalog_supplier_item WHERE id=%s", [link_id])
        other = self.supplier(name="Other supplier")
        with self.assertRaises(DatabaseError):
            CatalogSupplierItem.objects.filter(pk=link_id).update(supplier_id=other)
        self.assertEqual(str(CatalogSupplierItem.objects.get(pk=link_id).supplier_id), supplier_id)

    def test_links_are_unique_and_need_an_active_supplier_and_the_items_own_variant(self):
        item_id = self.create_item()
        other_item = self.create_item(internal_id="MSK-1", name="Synthetic mask")
        foreign_variant = self.add_variant(other_item, "MSK-1-S", {"Size": "S"})
        supplier_id = self.supplier()
        self.link(item_id, supplier_id)
        self.assertEqual(
            self.refusal(suppliers.add_supplier_item, item_id=item_id, supplier_id=supplier_id),
            "SUPPLIER_ITEM_EXISTS",
        )
        self.assertEqual(
            self.refusal(
                suppliers.add_supplier_item,
                item_id=item_id,
                supplier_id=self.supplier(name="Closed supplier", active=False),
            ),
            "SUPPLIER_INACTIVE",
        )
        self.assertEqual(
            self.refusal(
                suppliers.add_supplier_item,
                item_id=item_id,
                supplier_id=supplier_id,
                variant_id=foreign_variant,
            ),
            "CATALOG_VARIANT_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(
                suppliers.add_supplier_item,
                item_id=item_id,
                supplier_id=self.supplier(name="Long code"),
                supplier_item_code="x" * 101,
            ),
            "INVALID_SUPPLIER_ITEM_CODE",
        )
        with self.assertRaises(DatabaseError):
            CatalogSupplierItem.objects.create(
                organization_id=self.org.pk,
                item_id=item_id,
                variant_id=foreign_variant,
                variant_key=foreign_variant,
                supplier_id=supplier_id,
            )

    def test_the_variant_key_always_matches_the_variant(self):
        """A direct insert cannot dodge the once-per-item-or-variant rule with a wrong key."""
        item_id = self.create_item()
        medium = self.add_variant(item_id, "GLV-1-M", {"Size": "M"})
        supplier_id = self.supplier()
        for variant_id, key in ((medium, ""), (medium, "other"), (None, medium)):
            with self.subTest(variant_id=variant_id, key=key), self.assertRaises(DatabaseError):
                with transaction.atomic():
                    CatalogSupplierItem.objects.create(
                        organization_id=self.org.pk,
                        item_id=item_id,
                        variant_id=variant_id,
                        variant_key=key,
                        supplier_id=supplier_id,
                    )
        self.assertFalse(CatalogSupplierItem.objects.exists())

    def test_an_item_supplier_active_state_must_be_exact(self):
        item_id = self.create_item()
        link_id = self.link(item_id, self.supplier())
        for active in (None, "true"):
            data = {
                "operation_id": str(uuid4()),
                "action": "set_supplier_item_active",
                "supplier_item_id": link_id,
                "revision": "1",
            }
            if active is not None:
                data["active"] = active
            request = RequestFactory().post(f"/inventory/catalog/{item_id}/", data)
            request.cya_user = self.admin
            with self.subTest(active=active), test_agency_modules({INVENTORY}):
                self.assertEqual(catalog_item_page(request, item_id=item_id).status_code, 400)
        self.assertTrue(CatalogSupplierItem.objects.get(pk=link_id).active)

    def test_item_suppliers_need_the_catalog_grant(self):
        item_id = self.create_item()
        supplier_id = self.supplier()
        with self.assertRaises(CommandDenied):
            self.link(item_id, supplier_id, actor=self.supervisor)
        self.assertFalse(CatalogSupplierItem.objects.exists())

    def test_item_and_supplier_pages_show_the_link(self):
        item_id = self.create_item()
        supplier_id = self.supplier()
        path = f"/inventory/catalog/{item_id}/"
        request = RequestFactory().post(
            path,
            {
                "operation_id": str(uuid4()),
                "action": "add_supplier_item",
                "supplier_id": supplier_id,
                "supplier_item_code": "SMS-100",
            },
        )
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            self.assertEqual(catalog_item_page(request, item_id=item_id).status_code, 302)
            request = RequestFactory().get(path)
            request.cya_user = self.admin
            page = catalog_item_page(request, item_id=item_id)
            self.assertContains(page, "supplier item code SMS-100")
            self.assertContains(page, "Supplier added to the item")
            request = RequestFactory().get(f"/inventory/suppliers/{supplier_id}/")
            request.cya_user = self.admin
            self.assertContains(
                supplier_detail(request, supplier_id=supplier_id), "Synthetic exam glove"
            )


class SupplierDatabaseTests(CatalogCase):
    """Every supplier change is bound to its command and event at the database (issue #675)."""

    def create(self, **overrides):
        return self.invoke(suppliers.create_supplier, values={**ACME, **overrides}).body[
            "supplier_id"
        ]

    def row(self, supplier_id):
        return Supplier.objects.get(pk=supplier_id)

    def update(self, supplier_id, **changes):
        return self.invoke(
            suppliers.update_supplier,
            supplier_id=supplier_id,
            revision=self.row(supplier_id).revision,
            values={**ACME, **changes},
        )

    def set_active(self, supplier_id, active):
        return self.invoke(
            suppliers.set_supplier_active,
            supplier_id=supplier_id,
            revision=self.row(supplier_id).revision,
            active=active,
        )

    def execute_refused(self, sql, params, message):
        with (
            self.assertRaisesRegex(DatabaseError, message),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql, params)

    def withheld(self, command_type, run):
        """Run a supplier command with its event and row write withheld; returns its receipt."""
        known = set(CommandReceipt.objects.values_list("pk", flat=True))
        with (
            mock.patch.object(suppliers, "_write_event"),
            mock.patch.object(Supplier, "save"),
        ):
            run()
        return CommandReceipt.objects.exclude(pk__in=known).get(command_type=command_type)

    def insert_event(self, event_type, sequence, supplier_id, command, snapshot):
        with transaction.atomic():
            SupplierEvent.objects.create(
                organization=self.org,
                supplier_id=supplier_id,
                command=command,
                actor_user=self.admin,
                actor_roles_at_time=[],
                sequence=sequence,
                event_type=event_type,
                snapshot=snapshot,
                recorded_at=command.recorded_at,
            )

    def test_each_command_writes_one_event_and_the_row_is_its_latest_snapshot(self):
        supplier_id = self.create()
        # Text the database compares byte for byte: accents, case, an emoji and line breaks.
        self.update(
            supplier_id,
            name="Synthetic Médical Supply",
            address="2 Exämple Way\nSample Town\nSY1 2AB",
            notes="Synthetic notes \U0001f691",
        )
        self.set_active(supplier_id, False)
        self.set_active(supplier_id, True)

        row = self.row(supplier_id)
        events = list(row.events.order_by("sequence"))
        self.assertEqual(
            [(e.sequence, e.event_type, e.snapshot["revision"]) for e in events],
            [(1, "CREATED", 1), (2, "UPDATED", 2), (3, "DEACTIVATED", 3), (4, "REACTIVATED", 4)],
        )
        self.assertEqual(suppliers.snapshot(row), events[-1].snapshot)
        self.assertEqual(row.notes, "Synthetic notes \U0001f691")
        commands = CommandReceipt.objects.filter(command_type__startswith="SUPPLIER_")
        self.assertEqual(commands.count(), 4)
        for command in commands:
            with self.subTest(command=command.command_type):
                self.assertEqual(SupplierEvent.objects.filter(command=command).count(), 1)

    def test_a_direct_update_of_any_field_is_refused(self):
        supplier_id = self.create()
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        changes = [
            "name='Other Supply', name_key='other supply'",
            "name='SYNTHETIC MEDICAL SUPPLY'",  # a change of case only
            "name_key='other supply'",
            *(f"{field}='Changed'" for field in suppliers.FIELDS if field not in ("name", "notes")),
            "notes='Synthetic notés'",  # an accent only
            "service_vendor=1",
            "service_vendor=1, revision=revision+1",
            "active=0",
            "revision=revision+1",
            "phone='555-0199', revision=revision+1",
            "active=0, revision=revision+1",
        ]
        for change in changes:
            with self.subTest(change=change):
                self.execute_refused(
                    f"UPDATE supplier SET {change} WHERE id=%s", [supplier_id], "needs its event"
                )
        for sql, params in (
            ("UPDATE supplier SET organization_id=%s WHERE id=%s", [str(other.pk), supplier_id]),
            ("UPDATE supplier SET id=%s WHERE id=%s", [str(uuid4()), supplier_id]),
        ):
            with self.subTest(sql=sql[:40]):
                self.execute_refused(sql, params, "identity is fixed")
        self.assertEqual(
            suppliers.snapshot(self.row(supplier_id)),
            {
                **ACME,
                "service_vendor": False,
                "name_key": suppliers.name_key(ACME["name"]),
                "active": True,
                "revision": 1,
            },
        )

        # The commands still change it, and an earlier event cannot be replayed.
        self.update(supplier_id, phone="555-0199")
        self.set_active(supplier_id, False)
        for change in (
            "active=1, revision=2",
            "active=1, revision=revision+1",
            "phone='555-0100', revision=revision+1",
        ):
            with self.subTest(replay=change):
                self.execute_refused(
                    f"UPDATE supplier SET {change} WHERE id=%s", [supplier_id], "needs its event"
                )
        self.assertEqual(self.row(supplier_id).revision, 3)

    def test_events_are_bound_to_their_supplier_and_command(self):
        supplier_id = self.create()
        other_id = self.create(name="Other Supply")
        [created] = SupplierEvent.objects.filter(supplier_id=supplier_id)
        command = self.withheld(
            "SUPPLIER_UPDATE", lambda: self.update(supplier_id, phone="555-0199")
        )
        changed = {**suppliers.snapshot(self.row(supplier_id)), "phone": "555-0199", "revision": 2}
        other_changed = {**suppliers.snapshot(self.row(other_id)), "revision": 2}
        for label, args, message in (
            ("another supplier", ("UPDATED", 2, other_id, command, other_changed), "attribution"),
            ("wrong event type", ("DEACTIVATED", 2, supplier_id, command, changed), "attribution"),
            (
                "another command",
                ("UPDATED", 2, supplier_id, created.command, changed),
                "attribution",
            ),
            ("CREATED again", ("CREATED", 2, supplier_id, command, changed), "attribution"),
            ("sequence gap", ("UPDATED", 3, supplier_id, command, changed), "sequence mismatch"),
        ):
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, message):
                self.insert_event(*args)
        self.insert_event("UPDATED", 2, supplier_id, command, changed)
        self.assertEqual(SupplierEvent.objects.filter(supplier_id=other_id).count(), 1)

    def test_a_forged_or_mismatched_snapshot_is_refused(self):
        supplier_id = self.create()
        command = self.withheld(
            "SUPPLIER_UPDATE", lambda: self.update(supplier_id, phone="555-0199")
        )
        live = suppliers.snapshot(self.row(supplier_id))
        changed = {**live, "phone": "555-0199", "revision": 2}
        without_notes = {key: value for key, value in changed.items() if key != "notes"}
        without_key = {key: value for key, value in changed.items() if key != "name_key"}
        for label, snapshot in (
            ("the live revision", {**changed, "revision": 1}),
            ("a skipped revision", {**changed, "revision": 3}),
            ("revision as text", {**changed, "revision": "2"}),
            ("an update that deactivates", {**changed, "active": False}),
            ("active as a number", {**changed, "active": 1}),
            ("phone not text", {**changed, "phone": 5550199}),
            ("a missing field", without_notes),
            ("no name key", without_key),
            ("name key not text", {**changed, "name_key": 1}),
            ("an extra field", {**changed, "seed_key": None}),
        ):
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, "snapshot mismatch"):
                self.insert_event("UPDATED", 2, supplier_id, command, snapshot)
        self.insert_event("UPDATED", 2, supplier_id, command, changed)
        # The row may take that snapshot and nothing else.
        for change in (
            "phone='555-0198', revision=2",
            "phone='555-0199', notes='Other', revision=2",
            "phone='555-0199', active=0, revision=2",
            "phone='555-0199', revision=3",
            "phone='555-0199'",
        ):
            with self.subTest(change=change):
                self.execute_refused(
                    f"UPDATE supplier SET {change} WHERE id=%s", [supplier_id], "needs its event"
                )
        self.assertEqual(self.row(supplier_id).phone, ACME["phone"])

        # While the row has not taken that event, the supplier's next event is refused.
        second = self.withheld(
            "SUPPLIER_SET_ACTIVE",
            lambda: self.invoke(
                suppliers.set_supplier_active, supplier_id=supplier_id, revision=1, active=False
            ),
        )
        with self.assertRaisesRegex(DatabaseError, "never took"):
            self.insert_event(
                "DEACTIVATED", 3, supplier_id, second, {**live, "active": False, "revision": 2}
            )
        # Once it takes it, the commands go on from there.
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE supplier SET phone='555-0199', revision=2 WHERE id=%s", [supplier_id]
            )
        self.set_active(supplier_id, False)
        self.assertEqual(
            list(
                self.row(supplier_id)
                .events.order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "UPDATED", "DEACTIVATED"],
        )

    def test_a_deactivation_snapshot_keeps_the_rest_of_the_row(self):
        supplier_id = self.create()
        command = self.withheld(
            "SUPPLIER_SET_ACTIVE",
            lambda: self.invoke(
                suppliers.set_supplier_active, supplier_id=supplier_id, revision=1, active=False
            ),
        )
        closed = {**suppliers.snapshot(self.row(supplier_id)), "active": False, "revision": 2}
        for label, event_type, snapshot in (
            ("a renamed supplier", "DEACTIVATED", {**closed, "name": "Renamed"}),
            ("still active", "DEACTIVATED", {**closed, "active": True}),
            ("an active supplier reactivated", "REACTIVATED", {**closed, "active": True}),
        ):
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, "snapshot mismatch"):
                self.insert_event(event_type, 2, supplier_id, command, snapshot)
        self.insert_event("DEACTIVATED", 2, supplier_id, command, closed)

    def test_a_created_event_is_the_row_as_inserted(self):
        with mock.patch.object(suppliers, "_write_event"):
            supplier_id = self.create()
        command = CommandReceipt.objects.get(command_type="SUPPLIER_CREATE")
        live = suppliers.snapshot(self.row(supplier_id))
        self.assertEqual(
            live,
            {
                **ACME,
                "service_vendor": False,
                "name_key": suppliers.name_key(ACME["name"]),
                "active": True,
                "revision": 1,
            },
        )
        for label, snapshot in (
            ("another name", {**live, "name": "Other Supply"}),
            ("another name key", {**live, "name_key": "other supply"}),
            ("a name key of another case", {**live, "name_key": ACME["name"]}),
            ("another case", {**live, "name": ACME["name"].upper()}),
            ("another address", {**live, "address": "1 Example Way"}),
            ("a service vendor", {**live, "service_vendor": True}),
            ("a mark that is no boolean", {**live, "service_vendor": "false"}),
            ("no mark", {k: v for k, v in live.items() if k != "service_vendor"}),
            ("inactive", {**live, "active": False}),
            ("the next revision", {**live, "revision": 2}),
        ):
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, "snapshot mismatch"):
                self.insert_event("CREATED", 1, supplier_id, command, snapshot)
        self.insert_event("CREATED", 1, supplier_id, command, live)
        self.assertEqual(SupplierEvent.objects.filter(supplier_id=supplier_id).count(), 1)

    def test_a_name_key_its_event_does_not_record_is_refused(self):
        """Codex review on #678: a command-backed change cannot commit a matching key that its
        event does not record."""
        for label, forged in (
            ("the old key with a new name", False),
            ("the right name with another key", True),
        ):
            with self.subTest(label):
                supplier_id = self.create(name=f"{label} supplier")
                row_key = self.row(supplier_id).name_key
                event_key = "forged key" if forged else row_key
                command = self.withheld(
                    "SUPPLIER_UPDATE",
                    lambda sid=supplier_id: self.update(sid, name="Renamed Supply"),
                )
                live = suppliers.snapshot(self.row(supplier_id))
                # Valid command, sequence and next revision: the event itself is accepted.
                self.insert_event(
                    "UPDATED",
                    2,
                    supplier_id,
                    command,
                    {**live, "name": "Renamed Supply", "name_key": event_key, "revision": 2},
                )
                # The row cannot take any key but the event's: not the right one, not another.
                for key in ("renamed supply", "another key"):
                    self.execute_refused(
                        "UPDATE supplier SET name='Renamed Supply', name_key=%s, revision=2 "
                        "WHERE id=%s",
                        [key, supplier_id],
                        "needs its event",
                    )
                row = self.row(supplier_id)
                self.assertEqual(
                    (row.name, row.name_key, row.revision), (f"{label} supplier", row_key, 1)
                )

    def test_a_supplier_is_inserted_only_by_its_running_create_command(self):
        refused = "a new supplier needs its create command"
        key = suppliers.name_key(ACME["name"])

        def insert_refused(params):
            with (
                self.assertRaisesMessage(DatabaseError, refused),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(INSERT, params)

        # No command: neither the ORM nor raw SQL inserts a supplier.
        with self.assertRaisesMessage(DatabaseError, refused), transaction.atomic():
            Supplier.objects.create(organization=self.org, name=ACME["name"], name_key=key)
        insert_refused([str(uuid4()), str(self.org.pk), ACME["name"], key, True, 1])

        # A create command whose row, event and audit (whose guard needs the row) are withheld
        # leaves its receipt in flight: it admits only its own id, in its agency, active at
        # revision 1.
        with mock.patch("cya.core.audit_commands.append_audit"):
            command = self.withheld("SUPPLIER_CREATE", self.create)
        supplier_id = command.response_body["supplier_id"]
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        for label, params in (
            ("another id", [str(uuid4()), str(self.org.pk), ACME["name"], key, True, 1]),
            ("another agency", [supplier_id, str(other.pk), ACME["name"], key, True, 1]),
            ("a later revision", [supplier_id, str(self.org.pk), ACME["name"], key, True, 2]),
            ("inactive", [supplier_id, str(self.org.pk), ACME["name"], key, False, 1]),
        ):
            with self.subTest(label):
                insert_refused(params)
        self.assertFalse(Supplier.objects.filter(pk=supplier_id).exists())
        with connection.cursor() as cursor:
            cursor.execute(INSERT, [supplier_id, str(self.org.pk), ACME["name"], key, True, 1])

        # Its first event is CREATED: an update cannot be the supplier's first event.
        update = self.withheld(
            "SUPPLIER_UPDATE", lambda: self.update(supplier_id, phone="555-0199")
        )
        live = suppliers.snapshot(self.row(supplier_id))
        changed = {**live, **ACME, "phone": "555-0199", "revision": 2}
        with self.assertRaisesRegex(DatabaseError, "sequence mismatch"):
            self.insert_event("UPDATED", 1, supplier_id, update, changed)
        self.insert_event(
            "CREATED", 1, supplier_id, command, suppliers.snapshot(self.row(supplier_id))
        )

        # The command itself still adds a supplier, with its CREATED event.
        added = self.create(name="Synthetic Second Supply")
        self.assertEqual(
            list(self.row(added).events.values_list("sequence", "event_type")), [(1, "CREATED")]
        )
