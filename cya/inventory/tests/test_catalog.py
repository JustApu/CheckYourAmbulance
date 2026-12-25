"""Shared catalog: items, variants, barcodes and history (SPEC 10.6 CAT-1 to CAT-5; issue #580)."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import catalog
from cya.inventory.catalog_views import catalog_item as item_page
from cya.inventory.catalog_views import catalog_list as list_page
from cya.inventory.grants import set_inventory_grant
from cya.inventory.home_views import home as inventory_home
from cya.inventory.models import CatalogBarcode, CatalogEvent, CatalogItem, CatalogVariant
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup
from cya.testing.installed import installed

GLOVES = {
    "internal_id": "GLV-1",
    "name": "Synthetic exam glove",
    "base_unit": "each",
    "kind": "INVENTORY",
    "tracking_mode": "CONSUMABLE",
    "lot_policy": "OPTIONAL",
    "expiry_policy": "REQUIRED",
}


class CatalogCase(InventoryAuditCleanup, AgencyCase):
    def setUp(self):
        super().setUp()
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))
        if installed("vehicle_checks"):
            from cya.checklists.models import Vehicle

            self.vehicles = [
                Vehicle.objects.create(organization=self.org, display_name=f"Synthetic {n}")
                for n in ("A", "B")
            ]

    def invoke(self, command, actor=None, **kwargs):
        with test_agency_modules({INVENTORY}):
            return command(**kwargs, **self.context(actor or self.admin))

    def create_item(self, actor=None, **overrides):
        return self.invoke(catalog.create_item, actor, values={**GLOVES, **overrides}).body[
            "item_id"
        ]

    def add_variant(self, item_id, internal_id, attributes, **extra):
        return self.invoke(
            catalog.create_variant,
            item_id=item_id,
            values={"internal_id": internal_id, "attributes": attributes, **extra},
        ).body["variant_id"]

    def refusal(self, command, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(command, actor, **kwargs)
        return raised.exception.reason_code


class CatalogCommandTests(CatalogCase):
    def test_item_variant_and_barcode_changes_keep_complete_history(self):
        item_id = self.create_item(alternate_names=["Nitrile glove", "nitrile GLOVE"])
        self.invoke(
            catalog.update_item,
            item_id=item_id,
            revision=1,
            values={
                **GLOVES,
                "name": "Synthetic nitrile exam glove",
                "category": "PPE",
                "alternate_names": ["Nitrile glove", "nitrile GLOVE"],
            },
        )
        small = self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        medium = self.add_variant(item_id, "GLV-1-M", {"Size": "M"}, lot_policy="REQUIRED")
        self.invoke(
            catalog.update_variant,
            item_id=item_id,
            variant_id=small,
            revision=1,
            values={"internal_id": "GLV-1-S", "attributes": {"Size": "S"}, "notes": "Synthetic"},
        )
        self.invoke(
            catalog.set_variant_active, item_id=item_id, variant_id=small, revision=2, active=False
        )
        barcode_id = self.invoke(
            catalog.add_barcode, item_id=item_id, variant_id=medium, code="00012345678905"
        ).body["barcode_id"]
        self.invoke(catalog.retire_barcode, item_id=item_id, barcode_id=barcode_id)
        self.invoke(catalog.set_item_active, item_id=item_id, revision=2, active=False)

        item = CatalogItem.objects.get(pk=item_id)
        self.assertEqual(item.name, "Synthetic nitrile exam glove")
        self.assertEqual(item.alternate_names, ["Nitrile glove"])
        self.assertFalse(item.active)
        self.assertEqual(item.revision, 3)
        events = list(CatalogEvent.objects.filter(item_id=item_id).order_by("sequence"))
        self.assertEqual(
            [event.event_type for event in events],
            [
                "ITEM_CREATED",
                "ITEM_UPDATED",
                "VARIANT_CREATED",
                "VARIANT_CREATED",
                "VARIANT_UPDATED",
                "VARIANT_DEACTIVATED",
                "BARCODE_ADDED",
                "BARCODE_RETIRED",
                "ITEM_DEACTIVATED",
            ],
        )
        self.assertEqual([event.sequence for event in events], list(range(1, 10)))
        self.assertEqual(events[0].snapshot["name"], "Synthetic exam glove")
        self.assertEqual(events[1].snapshot["category"], "PPE")
        self.assertEqual(events[3].snapshot["lot_policy"], "REQUIRED")
        self.assertEqual(
            events[6].snapshot,
            {
                "code": "00012345678905",
                "variant_id": medium,
                "unit_conversion_id": None,
                "state": "ACTIVE",
            },
        )
        self.assertEqual(events[7].snapshot["state"], "RETIRED")
        self.assertEqual(events[0].command.command_type, "CATALOG_ITEM_CREATE")
        self.assertEqual(events[0].recorded_at, events[0].command.recorded_at)
        self.assertEqual(events[0].actor_user_id, str(self.admin.pk))
        audit = AuditEvent.objects.get(command=events[0].command, outcome="SUCCEEDED")
        self.assertEqual((audit.target_type, str(audit.target_id)), ("CATALOG_ITEM", item_id))
        self.assertEqual(
            audit.new_snapshot,
            {"schema_version": 1, "values": {"item_created": True, "kind": "INVENTORY"}},
        )

    def test_variants_inherit_settings_unless_they_override_them(self):
        item_id = self.create_item()
        item = CatalogItem.objects.get(pk=item_id)
        self.assertEqual(catalog.stock_targets(item), (item,))

        small = self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        large = self.add_variant(item_id, "GLV-1-L", {"Size": "L"}, expiry_policy="NOT_TRACKED")
        rows = {row.pk: row for row in CatalogVariant.objects.filter(item_id=item_id)}

        self.assertEqual(catalog.effective_settings(item, rows[small])["expiry_policy"], "REQUIRED")
        self.assertEqual(
            catalog.effective_settings(item, rows[large])["expiry_policy"], "NOT_TRACKED"
        )
        self.assertEqual(catalog.effective_settings(item, rows[large])["lot_policy"], "OPTIONAL")
        # Stock is held as a variant, never as the parent (CAT-2).
        self.assertEqual({row.pk for row in catalog.stock_targets(item)}, {small, large})

    def test_non_stock_items_and_services_carry_no_stock_settings(self):
        service = self.create_item(
            internal_id="SVC-1",
            name="Synthetic oxygen cylinder service",
            kind="SERVICE",
            tracking_mode=None,
            lot_policy=None,
            expiry_policy=None,
        )
        row = CatalogItem.objects.get(pk=service)
        self.assertEqual((row.tracking_mode, row.lot_policy, row.expiry_policy), (None, None, None))
        self.assertEqual(catalog.stock_targets(row), ())
        self.assertEqual(
            self.refusal(
                catalog.create_item,
                values={**GLOVES, "internal_id": "NS-1", "kind": "NON_STOCK"},
            ),
            "SETTINGS_NEED_INVENTORY_KIND",
        )
        self.assertEqual(
            self.refusal(
                catalog.create_variant,
                item_id=service,
                values={
                    "internal_id": "SVC-1-A",
                    "attributes": {"Size": "A"},
                    "lot_policy": "OPTIONAL",
                },
            ),
            "VARIANT_OVERRIDES_NEED_INVENTORY_KIND",
        )

    def test_items_and_variants_share_one_internal_id_namespace(self):
        item_id = self.create_item()
        self.add_variant(item_id, "GLV-1-S", {"Size": "S"})

        self.assertEqual(
            self.refusal(catalog.create_item, values={**GLOVES, "name": "Other"}),
            "INTERNAL_ID_EXISTS",
        )
        self.assertEqual(
            self.refusal(catalog.create_item, values={**GLOVES, "internal_id": "GLV-1-S"}),
            "INTERNAL_ID_EXISTS",
        )
        self.assertEqual(
            self.refusal(
                catalog.create_variant,
                item_id=item_id,
                values={"internal_id": "GLV-1", "attributes": {"Size": "M"}},
            ),
            "INTERNAL_ID_EXISTS",
        )
        # The database refuses a writer that skips the command's check.
        with self.assertRaises(DatabaseError):
            CatalogItem.objects.create(
                organization=self.org,
                internal_id="GLV-1-S",
                name="Bypass",
                base_unit="each",
                kind="SERVICE",
            )

    def test_invalid_input_is_refused_with_a_reason(self):
        cases = (
            ({"internal_id": "GLV 1"}, "INVALID_INTERNAL_ID"),
            ({"internal_id": "x" * 65}, "INVALID_INTERNAL_ID"),
            ({"name": "  "}, "INVALID_CATALOG_NAME"),
            ({"base_unit": ""}, "INVALID_BASE_UNIT"),
            ({"kind": "STOCK"}, "INVALID_CATALOG_KIND"),
            ({"tracking_mode": "BORROWED"}, "INVALID_TRACKING_MODE"),
            ({"lot_policy": None}, "INVALID_POLICY"),
            ({"alternate_names": ["ok"] * 21}, "INVALID_ALTERNATE_NAMES"),
            ({"notes": "x" * 2001}, "INVALID_NOTES"),
        )
        for change, reason in cases:
            with self.subTest(change=change):
                self.assertEqual(
                    self.refusal(catalog.create_item, values={**GLOVES, **change}), reason
                )
        item_id = self.create_item()
        self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        for values, reason in (
            ({"internal_id": "GLV-1-X", "attributes": {}}, "INVALID_VARIANT_ATTRIBUTES"),
            ({"internal_id": "GLV-1-X", "attributes": {"size": "s"}}, "VARIANT_ATTRIBUTES_EXIST"),
            (
                {"internal_id": "GLV-1-X", "attributes": {"Size": "M"}, "lot_policy": "SOMETIMES"},
                "INVALID_POLICY",
            ),
        ):
            with self.subTest(values=values):
                self.assertEqual(
                    self.refusal(catalog.create_variant, item_id=item_id, values=values), reason
                )
        self.assertEqual(
            self.refusal(catalog.add_barcode, item_id=item_id, code="has space"), "INVALID_BARCODE"
        )
        self.assertEqual(CatalogEvent.objects.filter(item_id=item_id).count(), 2)

    def test_a_barcode_is_assigned_to_one_active_record_and_free_after_retirement(self):
        gloves = self.create_item()
        masks = self.create_item(internal_id="MSK-1", name="Synthetic mask")
        barcode_id = self.invoke(catalog.add_barcode, item_id=gloves, code="ABC123").body[
            "barcode_id"
        ]

        self.assertEqual(
            self.refusal(catalog.add_barcode, item_id=masks, code="ABC123"), "BARCODE_ASSIGNED"
        )
        self.invoke(catalog.retire_barcode, item_id=gloves, barcode_id=barcode_id)
        self.invoke(catalog.add_barcode, item_id=masks, code="ABC123")

        self.assertEqual(
            list(
                CatalogBarcode.objects.filter(code="ABC123")
                .order_by("state")
                .values_list("item_id", "state")
            ),
            [(masks, "ACTIVE"), (gloves, "RETIRED")],
        )
        with self.assertRaises(DatabaseError):
            CatalogBarcode.objects.filter(pk=barcode_id).update(code="CHANGED")

    def test_stale_revisions_and_empty_changes_are_refused(self):
        item_id = self.create_item()
        self.invoke(
            catalog.update_item, item_id=item_id, revision=1, values={**GLOVES, "name": "Renamed"}
        )
        self.assertEqual(
            self.refusal(
                catalog.update_item, item_id=item_id, revision=1, values={**GLOVES, "name": "Again"}
            ),
            "STALE_REVISION",
        )
        self.assertEqual(
            self.refusal(
                catalog.update_item,
                item_id=item_id,
                revision=2,
                values={**GLOVES, "name": "Renamed"},
            ),
            "NO_CHANGE",
        )
        self.assertEqual(
            self.refusal(catalog.set_item_active, item_id=item_id, revision=2, active=True),
            "NO_CHANGE",
        )

    def test_catalog_changes_need_the_agency_root_catalog_grant(self):
        with self.assertRaises(CommandDenied):
            self.create_item(actor=self.supervisor)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="CATALOG_ITEM_CREATE", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertFalse(CatalogItem.objects.exists())

        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="catalog",
                location_id=None,
                effect="ALLOW",
                **self.context(self.admin),
            )
        item_id = self.create_item(actor=self.supervisor)

        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="ADMINISTRATOR",
                permission="catalog",
                location_id=None,
                effect="DENY",
                **self.context(self.admin),
            )
        with self.assertRaises(CommandDenied):
            self.invoke(catalog.set_item_active, item_id=item_id, revision=1, active=False)

    def test_catalog_commands_are_refused_without_inventory(self):
        with test_agency_modules(set()):
            with self.assertRaises(CommandDenied):
                catalog.create_item(values=GLOVES, **self.context(self.admin))
        self.assertFalse(CatalogItem.objects.exists())

    def test_another_agencys_item_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = CatalogItem.objects.create(
            organization=other,
            internal_id="GLV-1",
            name="Other agency glove",
            base_unit="each",
            kind="SERVICE",
        )
        # Internal IDs are unique per agency, not across agencies.
        self.create_item()
        self.assertEqual(
            self.refusal(catalog.update_item, item_id=str(foreign.pk), revision=1, values=GLOVES),
            "CATALOG_ITEM_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(catalog.add_barcode, item_id=str(foreign.pk), code="ZZZ"),
            "CATALOG_ITEM_NOT_FOUND",
        )
        foreign.refresh_from_db()
        self.assertEqual(foreign.name, "Other agency glove")

    def test_history_is_append_only_and_records_are_never_deleted(self):
        item_id = self.create_item()
        event = CatalogEvent.objects.get(item_id=item_id)
        with self.assertRaises(DatabaseError):
            CatalogEvent.objects.filter(pk=event.pk).update(event_type="ITEM_UPDATED")
        with self.assertRaises(DatabaseError):
            CatalogEvent.objects.filter(pk=event.pk).delete()
        with connection.cursor() as cursor, self.assertRaises(DatabaseError):
            cursor.execute("DELETE FROM catalog_item WHERE id=%s", [item_id])
        self.assertTrue(CatalogItem.objects.filter(pk=item_id).exists())

    def test_concurrent_creates_with_one_internal_id_have_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")

        def create(actor):
            try:
                return self.create_item(actor=actor)
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(create, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, CommandRefused) for result in results), 1)
        self.assertEqual(CatalogItem.objects.filter(internal_id="GLV-1").count(), 1)

    def test_concurrent_direct_writers_cannot_share_an_internal_id(self):
        """The namespace triggers serialize on the agency row, not only the commands do."""
        item = CatalogItem.objects.get(pk=self.create_item())
        inserted = threading.Event()

        def add_item():
            try:
                with transaction.atomic():
                    CatalogItem.objects.create(
                        organization_id=self.org.pk, **{**GLOVES, "internal_id": "RACE-1"}
                    )
                    inserted.set()
                    time.sleep(1.5)
                return "item"
            except DatabaseError as error:
                return error
            finally:
                inserted.set()
                connection.close()

        def add_variant():
            inserted.wait(10)
            try:
                with transaction.atomic():
                    CatalogVariant.objects.create(
                        organization_id=self.org.pk,
                        item=item,
                        internal_id="RACE-1",
                        attributes={"Size": "L"},
                    )
                return "variant"
            except DatabaseError as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(add_item), pool.submit(add_variant)]
            results = [future.result() for future in results]
        self.assertEqual(results[0], "item")
        self.assertIsInstance(results[1], DatabaseError)
        self.assertFalse(CatalogVariant.objects.filter(internal_id="RACE-1").exists())


class CatalogPageTests(CatalogCase):
    def get(self, view, user, path="/inventory/catalog/", data=None, **kwargs):
        request = RequestFactory().get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def post(self, view, user, data, path="/inventory/catalog/", **kwargs):
        request = RequestFactory().post(path, {"operation_id": str(uuid4()), **data})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_a_missing_or_malformed_active_state_is_a_bad_request(self):
        item_id = self.create_item()
        variant_id = self.add_variant(item_id, "GLV-1-S", {"Size": "S"})
        path = f"/inventory/catalog/{item_id}/"
        for data in (
            {"action": "set_item_active", "revision": "1"},
            {"action": "set_item_active", "revision": "1", "active": "false"},
            {"action": "set_variant_active", "revision": "1", "variant_id": variant_id},
            {
                "action": "set_variant_active",
                "revision": "1",
                "variant_id": variant_id,
                "active": "",
            },
        ):
            with self.subTest(data=data):
                response = self.post(item_page, self.admin, data, path=path, item_id=item_id)
                self.assertEqual(response.status_code, 400)
        self.assertTrue(CatalogItem.objects.get(pk=item_id).active)
        self.assertTrue(CatalogVariant.objects.get(pk=variant_id).active)
        self.assertFalse(
            AuditEvent.objects.filter(
                action__in=["CATALOG_ITEM_SET_ACTIVE", "CATALOG_VARIANT_SET_ACTIVE"]
            ).exists()
        )

    def test_item_history_shows_recorded_values_and_reaches_older_changes(self):
        item_id = self.create_item(notes="Synthetic first note")
        self.invoke(
            catalog.update_item,
            item_id=item_id,
            revision=1,
            values={**GLOVES, "notes": "Synthetic second note"},
        )
        path = f"/inventory/catalog/{item_id}/"
        page = self.get(item_page, self.admin, path=path, item_id=item_id)
        # The superseded note is visible only in the earlier change's recorded values.
        self.assertContains(page, "<dd>Synthetic first note</dd>", html=False)
        self.assertContains(page, "<dd>Synthetic second note</dd>", html=False)
        self.assertNotContains(page, "Older changes")

        revision = 2
        for _ in range(25):
            for active in (False, True):
                self.invoke(
                    catalog.set_item_active, item_id=item_id, revision=revision, active=active
                )
                revision += 1
        # 52 changes: the newest 50 on the first page, the two oldest on the next.
        page = self.get(item_page, self.admin, path=path, item_id=item_id)
        self.assertNotContains(page, "Item created")
        self.assertContains(page, "?history=50#item-history-heading")
        older = self.get(item_page, self.admin, path=path, data={"history": "50"}, item_id=item_id)
        self.assertContains(older, "Item created")
        self.assertContains(older, "<dd>Synthetic first note</dd>", html=False)
        self.assertContains(older, "?history=0#item-history-heading")
        self.assertNotContains(older, "Older changes")
        for bad in ("-5", "x"):
            with self.subTest(history=bad):
                page = self.get(
                    item_page, self.admin, path=path, data={"history": bad}, item_id=item_id
                )
                self.assertNotContains(page, "Item created")

    def test_catalog_page_lists_and_searches_items(self):
        self.create_item(alternate_names=["Nitrile glove"])
        masks = self.create_item(internal_id="MSK-1", name="Synthetic mask", category="Airway")
        self.invoke(catalog.set_item_active, item_id=masks, revision=1, active=False)

        response = self.get(list_page, self.admin)
        self.assertContains(response, "Synthetic exam glove")
        self.assertNotContains(response, "Synthetic mask")
        self.assertContains(
            self.get(list_page, self.admin, data={"inactive": "1"}), "Synthetic mask"
        )
        self.assertContains(self.get(list_page, self.admin, data={"q": "nitrile"}), "GLV-1")
        self.assertNotContains(self.get(list_page, self.admin, data={"q": "airway"}), "GLV-1")

    def test_catalog_pages_without_the_grant_are_denied_and_audited(self):
        item_id = self.create_item()
        self.assertEqual(self.get(list_page, self.crew).status_code, 403)
        self.assertEqual(
            self.get(
                item_page, self.crew, path=f"/inventory/catalog/{item_id}/", item_id=item_id
            ).status_code,
            403,
        )
        self.assertEqual(
            AuditEvent.objects.filter(
                action="MANAGE_INVENTORY_CATALOG", outcome="DENIED", actor_user=self.crew
            ).count(),
            2,
        )
        home = RequestFactory().get("/inventory/")
        home.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            self.assertContains(inventory_home(home), "/inventory/catalog/")

    def test_creating_an_item_from_the_page_opens_it(self):
        response = self.post(
            list_page,
            self.admin,
            {**GLOVES, "alternate_names": "Nitrile glove\n\nLatex-free glove"},
        )
        item = CatalogItem.objects.get(internal_id="GLV-1")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"/inventory/catalog/{item.pk}/?saved=1")
        self.assertEqual(item.alternate_names, ["Nitrile glove", "Latex-free glove"])

        duplicate = self.post(list_page, self.admin, GLOVES)
        self.assertEqual(duplicate.status_code, 409)
        self.assertContains(duplicate, "already used by another item or variant", status_code=409)

    def test_item_page_adds_variants_and_barcodes_and_shows_history(self):
        item_id = self.create_item()
        path = f"/inventory/catalog/{item_id}/"
        response = self.post(
            item_page,
            self.admin,
            {
                "action": "add_variant",
                "internal_id": "GLV-1-S",
                "attributes": "Size: S\nColor: Blue",
            },
            path=path,
            item_id=item_id,
        )
        self.assertEqual(response.status_code, 302)
        variant = CatalogVariant.objects.get(internal_id="GLV-1-S")
        self.assertEqual(variant.attributes, {"Color": "Blue", "Size": "S"})
        self.post(
            item_page,
            self.admin,
            {"action": "add_barcode", "code": "GLV1S", "variant_id": str(variant.pk)},
            path=path,
            item_id=item_id,
        )
        stale = self.post(
            item_page,
            self.admin,
            {"action": "set_item_active", "revision": "9", "active": "0"},
            path=path,
            item_id=item_id,
        )
        self.assertContains(stale, "Someone else changed this record", status_code=409)

        page = self.get(item_page, self.admin, path=path, item_id=item_id)
        self.assertContains(page, "Size: S")
        self.assertContains(page, "GLV1S")
        self.assertContains(page, "Variant added")
        self.assertContains(page, "Barcode added")
        self.assertContains(page, self.admin.display_name)

    def test_another_agencys_item_page_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = CatalogItem.objects.create(
            organization=other,
            internal_id="OTHER-1",
            name="Other agency item",
            base_unit="each",
            kind="SERVICE",
        )
        with self.assertRaises(Http404):
            self.get(
                item_page,
                self.admin,
                path=f"/inventory/catalog/{foreign.pk}/",
                item_id=str(foreign.pk),
            )
