"""Shared supplier directory and an item's suppliers (SPEC 10.6 CAT-8; issue #582)."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.inventory import suppliers
from cya.inventory.catalog_views import catalog_item as catalog_item_page
from cya.inventory.commands import create_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import CatalogEvent, CatalogSupplierItem, Supplier, SupplierEvent
from cya.inventory.supplier_views import supplier_detail, supplier_list
from cya.inventory.tests.test_catalog import CatalogCase
from cya.routing.modules import INVENTORY, test_agency_modules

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


class SupplierCommandTests(CatalogCase):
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

    def test_a_receiver_may_add_a_supplier_only_where_the_agency_allows_it(self):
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
        # The agency setting defaults to no: a receiver without catalog access is refused.
        with self.assertRaises(CommandDenied):
            self.create(actor=self.supervisor, name="Dock supplier")
        with patch.object(suppliers, "receiving_may_add_suppliers", return_value=True):
            with self.assertRaises(CommandDenied):
                # Not at a location where they manage stock.
                self.invoke(
                    suppliers.create_supplier,
                    self.crew,
                    values={**ACME, "name": "Crew supplier"},
                    receiving_location_id=dock,
                )
            supplier_id = self.invoke(
                suppliers.create_supplier,
                self.supervisor,
                values={**ACME, "name": "Dock supplier"},
                receiving_location_id=dock,
            ).body["supplier_id"]
            with self.assertRaises(CommandDenied):
                # Receiving grants creation only, never directory management.
                self.invoke(
                    suppliers.set_supplier_active,
                    self.supervisor,
                    supplier_id=supplier_id,
                    revision=1,
                    active=False,
                )
        audit = AuditEvent.objects.get(action="SUPPLIER_CREATE", outcome="SUCCEEDED")
        self.assertEqual(audit.new_snapshot["values"]["while_receiving"], True)

    def test_supplier_commands_are_refused_without_inventory(self):
        with test_agency_modules(set()):
            with self.assertRaises(CommandDenied):
                suppliers.create_supplier(values=ACME, **self.context(self.admin))
        self.assertFalse(Supplier.objects.exists())

    def test_another_agencys_supplier_is_not_found_and_names_are_per_agency(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = Supplier.objects.create(
            organization=other, name=ACME["name"], name_key=suppliers.name_key(ACME["name"])
        )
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
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = Supplier.objects.create(organization=other, name="Other", name_key="other")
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
