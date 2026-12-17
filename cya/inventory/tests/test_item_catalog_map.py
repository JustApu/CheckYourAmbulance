"""Inspection item to catalog item mappings and the both-modules gate (SPEC 10.16 INT-1, INT-2,
§3.3 row "Map an inspection item to equivalent catalog items", §3.3a; issue #610)."""

import importlib
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.models import Organization
from cya.checklists.models import Item
from cya.checklists.tests.support import ChecklistCase, InventoryAuditCleanup
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import catalog, item_catalog_map
from cya.inventory.grants import set_inventory_grant
from cya.inventory.item_catalog_map_views import item_catalog_map as map_page
from cya.inventory.models import CatalogItem, CatalogVariant, InspectionItemCatalogMap
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules

BOTH_MODULES = {INVENTORY, VEHICLE_CHECKS}
GLOVES = {
    "internal_id": "GLV-1",
    "name": "Synthetic exam glove",
    "base_unit": "each",
    "kind": "INVENTORY",
    "tracking_mode": "CONSUMABLE",
    "lot_policy": "OPTIONAL",
    "expiry_policy": "REQUIRED",
}
MASKS = {**GLOVES, "internal_id": "MSK-1", "name": "Synthetic oxygen mask"}
MONITOR = {
    **GLOVES,
    "internal_id": "MON-1",
    "name": "Synthetic cardiac monitor",
    "tracking_mode": "INDIVIDUAL",
    "lot_policy": "NOT_TRACKED",
    "expiry_policy": "NOT_TRACKED",
}
KIT_BAG = {
    **GLOVES,
    "internal_id": "BAG-1",
    "name": "Synthetic kit bag",
    "tracking_mode": "RETURNABLE",
    "lot_policy": "NOT_TRACKED",
    "expiry_policy": "NOT_TRACKED",
}
SERVICE = {
    "internal_id": "SVC-1",
    "name": "Synthetic oxygen refill service",
    "base_unit": "each",
    "kind": "NON_STOCK",
}


class ItemCatalogMapCase(InventoryAuditCleanup, ChecklistCase):
    def setUp(self):
        super().setUp()
        from cya.authorization.inventory_bootstrap import bootstrap_inventory_access

        bootstrap_inventory_access(str(self.org.pk))
        self.gloves = self.catalog_item(GLOVES)
        self.small = self.invoke(
            catalog.create_variant,
            item_id=self.gloves,
            values={"internal_id": "GLV-1-S", "attributes": {"Size": "S"}},
        ).body["variant_id"]
        self.oxygen_masks = self.catalog_item(MASKS)

    def invoke(self, command, actor=None, modules=None, **kwargs):
        with test_agency_modules(BOTH_MODULES if modules is None else modules):
            return command(**kwargs, **self.context(actor or self.admin))

    def catalog_item(self, values):
        return self.invoke(catalog.create_item, values=values).body["item_id"]

    def map(self, actor=None, modules=None, item=None, catalog_item=None, **kwargs):
        return self.invoke(
            item_catalog_map.map_item,
            actor,
            modules,
            inspection_item_id=str((item or self.masks).pk),
            catalog_item_id=catalog_item or self.gloves,
            **kwargs,
        )

    def unmap(self, actor=None, item=None, catalog_item=None, **kwargs):
        return self.invoke(
            item_catalog_map.unmap_item,
            actor,
            inspection_item_id=str((item or self.masks).pk),
            catalog_item_id=catalog_item or self.gloves,
            **kwargs,
        )

    def refusal(self, run, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            run(**kwargs)
        return raised.exception.reason_code

    def deactivate(self, item_id, variant_id=None):
        if variant_id is None:
            revision = CatalogItem.objects.get(pk=item_id).revision
            self.invoke(catalog.set_item_active, item_id=item_id, revision=revision, active=False)
            return
        revision = CatalogVariant.objects.get(pk=variant_id).revision
        self.invoke(
            catalog.set_variant_active,
            item_id=item_id,
            variant_id=variant_id,
            revision=revision,
            active=False,
        )

    def set_catalog(self, role, effect):
        with test_agency_modules(BOTH_MODULES):
            set_inventory_grant(
                built_in_role=role,
                permission="catalog",
                location_id=None,
                effect=effect,
                **self.context(self.admin),
            )


class MapCommandTests(ItemCatalogMapCase):
    def test_an_administrator_with_catalog_management_maps_and_unmaps(self):
        first = self.map()
        variant = self.map(variant_id=self.small)
        second = self.map(catalog_item=self.oxygen_masks)
        self.assertEqual(first.body["code"], "INSPECTION_ITEM_CATALOG_MAP_SET")
        self.assertEqual((first.body["effect"], first.body["revision"]), ("MAPPED", 1))
        current = item_catalog_map.current_mappings(str(self.org.pk), self.masks.pk)
        self.assertEqual(
            sorted(
                (str(m.catalog_item.pk), str(m.catalog_variant.pk) if m.catalog_variant else None)
                for m in current
            ),
            sorted([(self.gloves, None), (self.gloves, self.small), (self.oxygen_masks, None)]),
        )
        self.unmap(expected_revision=1)
        current = item_catalog_map.current_mappings(str(self.org.pk), self.masks.pk)
        self.assertEqual(
            {m.map_id for m in current}, {variant.body["map_id"], second.body["map_id"]}
        )
        # Another inspection item has none of these mappings.
        self.assertEqual(item_catalog_map.current_mappings(str(self.org.pk), self.suction.pk), [])

    def test_revisions_form_a_history_with_one_audit_event_each(self):
        mapped = self.map(expected_revision=0)
        unmapped = self.unmap(expected_revision=1)
        again = self.map(expected_revision=2)
        rows = list(
            InspectionItemCatalogMap.objects.filter(inspection_item=self.masks).order_by("revision")
        )
        self.assertEqual(
            [(row.revision, row.effect) for row in rows],
            [(1, "MAPPED"), (2, "UNMAPPED"), (3, "MAPPED")],
        )
        self.assertIsNone(rows[0].prior_map_id)
        self.assertEqual(rows[1].prior_map_id, rows[0].pk)
        self.assertEqual(rows[2].prior_map_id, rows[1].pk)
        self.assertEqual(
            [str(row.pk) for row in rows],
            [mapped.body["map_id"], unmapped.body["map_id"], again.body["map_id"]],
        )
        for row in rows:
            with self.subTest(revision=row.revision):
                self.assertEqual(row.variant_key, "")
                self.assertEqual(row.command.command_type, "INSPECTION_ITEM_CATALOG_MAP_SET")
                self.assertEqual(row.recorded_at, row.command.recorded_at)
                self.assertEqual(row.actor_user_id, str(self.admin.pk))
                self.assertIn("ADMINISTRATOR", row.actor_roles_at_time)
                audits = AuditEvent.objects.filter(command=row.command, outcome="SUCCEEDED")
                self.assertEqual(audits.count(), 1)
                audit = audits.get()
                self.assertEqual(
                    (audit.target_type, str(audit.target_id)),
                    ("INSPECTION_ITEM_CATALOG_MAP", str(row.pk)),
                )
                self.assertEqual(audit.new_snapshot["values"]["effect"], row.effect)
                self.assertEqual(audit.new_snapshot["values"]["revision"], row.revision)
        self.assertEqual(
            AuditEvent.objects.get(command=rows[1].command).prior_snapshot["values"]["effect"],
            "MAPPED",
        )
        history = item_catalog_map.history(str(self.org.pk), self.masks.pk)
        self.assertEqual([row.revision for row in history], [3, 2, 1])

    def test_each_refusal(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign_item = Item.objects.create(organization=other, label="Other agency masks")
        foreign_catalog = CatalogItem.objects.create(
            organization=other,
            internal_id="GLV-1",
            name="Other agency glove",
            base_unit="each",
            kind="SERVICE",
        )
        service = self.catalog_item(SERVICE)
        monitor = self.catalog_item(MONITOR)
        kit_bag = self.catalog_item(KIT_BAG)
        unknown = str(uuid4())
        cases = {
            "ITEM_NOT_FOUND": [
                lambda: self.invoke(
                    item_catalog_map.map_item,
                    inspection_item_id=unknown,
                    catalog_item_id=self.gloves,
                ),
                lambda: self.invoke(
                    item_catalog_map.map_item,
                    inspection_item_id=str(foreign_item.pk),
                    catalog_item_id=self.gloves,
                ),
            ],
            "CATALOG_ITEM_NOT_FOUND": [
                lambda: self.map(catalog_item=unknown),
                lambda: self.map(catalog_item=str(foreign_catalog.pk)),
            ],
            "VARIANT_NOT_FOUND": [
                lambda: self.map(variant_id=unknown),
                # A variant of another catalog item.
                lambda: self.map(catalog_item=self.oxygen_masks, variant_id=self.small),
            ],
            "NOT_STOCKED": [
                lambda: self.map(catalog_item=service),
                lambda: self.map(catalog_item=monitor),
                # Returnable stock is assigned, not withdrawn, so it cannot restock (#610 review).
                lambda: self.map(catalog_item=kit_bag),
            ],
            "NOT_MAPPED": [lambda: self.unmap(), lambda: self.unmap(variant_id=self.small)],
            "INVALID_REVISION": [lambda: self.map(expected_revision=-1)],
        }
        for code, runs in cases.items():
            for index, run in enumerate(runs):
                with self.subTest(code=code, case=index):
                    self.assertEqual(self.refusal(run), code)
        self.assertFalse(InspectionItemCatalogMap.objects.exists())
        self.map()
        self.assertEqual(self.refusal(self.map), "ALREADY_MAPPED")
        self.assertEqual(self.refusal(self.map, expected_revision=0), "STALE")
        self.assertEqual(self.refusal(self.unmap, expected_revision=2), "STALE")
        self.unmap(expected_revision=1)
        self.assertEqual(self.refusal(self.unmap), "NOT_MAPPED")
        self.assertEqual(InspectionItemCatalogMap.objects.count(), 2)
        self.assertEqual(
            set(
                AuditEvent.objects.filter(
                    action="INSPECTION_ITEM_CATALOG_MAP_SET", outcome="FAILED"
                ).values_list("reason_code", flat=True)
            ),
            {
                "ITEM_NOT_FOUND",
                "CATALOG_ITEM_NOT_FOUND",
                "VARIANT_NOT_FOUND",
                "NOT_STOCKED",
                "NOT_MAPPED",
                "INVALID_REVISION",
                "ALREADY_MAPPED",
                "STALE",
            },
        )

    def test_only_an_active_catalog_item_or_variant_can_be_newly_mapped(self):
        """A new mapping names an active item and variant (issue #610 review); a mapping made
        before its target was deactivated can still be removed."""
        self.map()
        self.deactivate(self.gloves, self.small)
        self.assertEqual(self.refusal(self.map, variant_id=self.small), "VARIANT_INACTIVE")
        self.deactivate(self.oxygen_masks)
        self.assertEqual(self.refusal(self.map, catalog_item=self.oxygen_masks), "ITEM_INACTIVE")
        self.deactivate(self.gloves)
        self.unmap(expected_revision=1)
        self.assertEqual(
            list(
                InspectionItemCatalogMap.objects.order_by("recorded_at", "revision").values_list(
                    "effect", flat=True
                )
            ),
            ["MAPPED", "UNMAPPED"],
        )
        self.assertEqual(
            set(
                AuditEvent.objects.filter(
                    action="INSPECTION_ITEM_CATALOG_MAP_SET", outcome="FAILED"
                ).values_list("reason_code", flat=True)
            ),
            {"VARIANT_INACTIVE", "ITEM_INACTIVE"},
        )

    def test_without_catalog_management_an_administrator_is_denied(self):
        self.set_catalog("ADMINISTRATOR", "DENY")
        with self.assertRaises(CommandDenied):
            self.map()
        self.assertFalse(InspectionItemCatalogMap.objects.exists())
        self.assertTrue(
            AuditEvent.objects.filter(
                action="INSPECTION_ITEM_CATALOG_MAP_SET", outcome="DENIED", actor_user=self.admin
            ).exists()
        )

    def test_catalog_management_without_the_administrator_role_is_denied(self):
        self.set_catalog("SUPERVISOR", "ALLOW")
        with self.assertRaises(CommandDenied):
            self.map(actor=self.supervisor)
        with self.assertRaises(CommandDenied):
            self.map(actor=self.crew)
        self.assertFalse(InspectionItemCatalogMap.objects.exists())
        self.assertTrue(
            AuditEvent.objects.filter(
                action="INSPECTION_ITEM_CATALOG_MAP_SET",
                outcome="DENIED",
                actor_user=self.supervisor,
            ).exists()
        )

    def test_permission_is_checked_before_records_are_revealed(self):
        self.set_catalog("SUPERVISOR", "ALLOW")
        with self.assertRaises(CommandDenied):
            self.invoke(
                item_catalog_map.map_item,
                self.supervisor,
                inspection_item_id=str(uuid4()),
                catalog_item_id=str(uuid4()),
            )

    def test_concurrent_maps_of_one_pair_have_one_winner(self):
        self.grant(self.supervisor, "ADMINISTRATOR")

        def run(actor):
            try:
                return self.map(actor=actor)
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, (self.admin, self.supervisor)))
        refused = [result for result in results if isinstance(result, CommandRefused)]
        self.assertEqual(len(refused), 1, results)
        self.assertEqual(refused[0].reason_code, "ALREADY_MAPPED")
        self.assertEqual(InspectionItemCatalogMap.objects.count(), 1)
        self.assertEqual(InspectionItemCatalogMap.objects.get().revision, 1)


class BothModulesGateTests(ItemCatalogMapCase):
    def page(self, user, modules, method="get", data=None):
        path = f"/administration/item-names/{self.masks.pk}/catalog/"
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path)
        request.cya_user = user
        with test_agency_modules(modules):
            return map_page(request, item_id=str(self.masks.pk))

    def test_with_one_module_the_command_is_refused_and_the_page_is_hidden(self):
        for modules in ({INVENTORY}, {VEHICLE_CHECKS}, set()):
            with self.subTest(modules=sorted(modules)):
                with self.assertRaises(CommandDenied):
                    self.map(modules=modules)
                self.assertEqual(self.page(self.admin, modules).status_code, 404)
                self.assertEqual(
                    self.page(
                        self.admin,
                        modules,
                        "post",
                        {"action": "map", "catalog_item_id": self.gloves},
                    ).status_code,
                    404,
                )
        self.assertFalse(InspectionItemCatalogMap.objects.exists())
        self.assertTrue(
            AuditEvent.objects.filter(
                action="INSPECTION_ITEM_CATALOG_MAP_SET", outcome="DENIED"
            ).exists()
        )

    def test_with_both_modules_the_page_lists_maps_and_unmaps(self):
        page = self.page(self.admin, BOTH_MODULES)
        self.assertContains(page, "not mapped to any catalog item")
        self.assertContains(page, 'name="operation_id"')
        self.assertContains(page, '<label for="map-catalog-item">')
        self.assertContains(page, "GLV-1-S")
        response = self.page(
            self.admin,
            BOTH_MODULES,
            "post",
            {"action": "map", "catalog_item_id": self.gloves, "variant_id": self.small},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].endswith("?saved=map"))
        page = self.page(self.admin, BOTH_MODULES)
        self.assertContains(page, "Synthetic exam glove (GLV-1)")
        self.assertContains(page, "Remove the mapping to Synthetic exam glove")
        response = self.page(
            self.admin,
            BOTH_MODULES,
            "post",
            {
                "action": "unmap",
                "catalog_item_id": self.gloves,
                "variant_id": self.small,
                "expected_revision": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(item_catalog_map.current_mappings(str(self.org.pk), self.masks.pk), [])

    def test_a_page_refusal_is_shown_and_changes_nothing(self):
        self.map()
        response = self.page(
            self.admin, BOTH_MODULES, "post", {"action": "map", "catalog_item_id": self.gloves}
        )
        self.assertContains(response, "already mapped", status_code=409)
        self.assertEqual(InspectionItemCatalogMap.objects.count(), 1)

    def test_the_page_is_denied_without_the_role_or_catalog_management(self):
        self.set_catalog("SUPERVISOR", "ALLOW")
        self.assertEqual(self.page(self.supervisor, BOTH_MODULES).status_code, 403)
        self.set_catalog("ADMINISTRATOR", "DENY")
        self.assertEqual(self.page(self.admin, BOTH_MODULES).status_code, 403)
        self.assertEqual(
            AuditEvent.objects.filter(
                action="MAP_INSPECTION_ITEM_CATALOG_ITEMS", outcome="DENIED"
            ).count(),
            2,
        )

    def test_another_agencys_item_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = Item.objects.create(organization=other, label="Other agency masks")
        request = RequestFactory().get(f"/administration/item-names/{foreign.pk}/catalog/")
        request.cya_user = self.admin
        with test_agency_modules(BOTH_MODULES), self.assertRaises(Http404):
            map_page(request, item_id=str(foreign.pk))

    def test_the_alternate_names_page_links_the_mapping_only_with_both_modules(self):
        from cya.kits.item_alias_views import item_names

        def names(modules):
            request = RequestFactory().get(f"/administration/item-names/{self.masks.pk}/")
            request.cya_user = self.admin
            with test_agency_modules(modules):
                return item_names(request, item_id=str(self.masks.pk))

        link = f"/administration/item-names/{self.masks.pk}/catalog/"
        self.assertContains(names(BOTH_MODULES), link)
        self.assertNotContains(names({VEHICLE_CHECKS}), link)


class MapDatabaseTests(ItemCatalogMapCase):
    def execute_refused(self, sql, params, message):
        with (
            self.assertRaisesRegex(DatabaseError, message),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql, params)

    def row(self, row, **changes):
        values = {
            "organization_id": row.organization_id,
            "inspection_item_id": row.inspection_item_id,
            "catalog_item_id": row.catalog_item_id,
            "catalog_variant_id": row.catalog_variant_id,
            "variant_key": row.variant_key,
            "effect": row.effect,
            "revision": row.revision,
            "prior_map_id": row.prior_map_id,
            "command_id": row.command_id,
            "actor_user_id": row.actor_user_id,
            "actor_roles_at_time": row.actor_roles_at_time,
            "actor_custom_roles_at_time": row.actor_custom_roles_at_time,
            "recorded_at": row.recorded_at,
            **changes,
        }
        with transaction.atomic():
            return InspectionItemCatalogMap.objects.create(id=str(uuid4()), **values)

    def test_rows_are_append_only(self):
        map_id = self.map().body["map_id"]
        for sql in (
            "UPDATE inspection_item_catalog_map SET effect='UNMAPPED' WHERE id=%s",
            "UPDATE inspection_item_catalog_map SET revision=revision WHERE id=%s",
            "DELETE FROM inspection_item_catalog_map WHERE id=%s",
        ):
            with self.subTest(sql=sql):
                self.execute_refused(sql, [map_id], "append-only table")
        self.assertEqual(InspectionItemCatalogMap.objects.get(pk=map_id).effect, "MAPPED")

    def test_a_raw_insert_outside_its_command_is_refused(self):
        first = InspectionItemCatalogMap.objects.get(pk=self.map().body["map_id"])
        cases = [
            # The receipt already has its row: no command is running.
            {"effect": "UNMAPPED", "revision": 2, "prior_map_id": first.pk},
            # Another inspection item, as a first revision.
            {"inspection_item_id": self.suction.pk, "prior_map_id": None},
        ]
        for changes in cases:
            with self.subTest(changes=sorted(changes)):
                with self.assertRaisesRegex(DatabaseError, "written only by its command"):
                    self.row(first, **changes)
        # A receipt of another command does not make a mapping either.
        other = CommandReceipt.objects.exclude(command_type="INSPECTION_ITEM_CATALOG_MAP_SET")
        with self.assertRaisesRegex(DatabaseError, "written only by its command"):
            self.row(first, command_id=other.first().pk, inspection_item_id=self.suction.pk)
        self.assertEqual(InspectionItemCatalogMap.objects.count(), 1)

    def test_the_command_writes_exactly_its_own_row(self):
        """Within its command, a row must still be the response's row, at the next revision,
        of consumable stock and a variant of the item."""
        written = []
        real_create = InspectionItemCatalogMap.objects.create

        def tamper(**values):
            written.append(values)
            return real_create(**{**values, **self.tampering})

        monitor = CatalogItem.objects.get(pk=self.catalog_item(MONITOR))
        kit_bag = CatalogItem.objects.get(pk=self.catalog_item(KIT_BAG))
        masks = CatalogItem.objects.get(pk=self.oxygen_masks)
        small = CatalogVariant.objects.get(pk=self.small)
        retired = self.catalog_item({**GLOVES, "internal_id": "GLV-R", "name": "Synthetic retired"})
        retired_small = self.invoke(
            catalog.create_variant,
            item_id=self.gloves,
            values={"internal_id": "GLV-1-R", "attributes": {"Size": "R"}},
        ).body["variant_id"]
        self.deactivate(retired)
        self.deactivate(self.gloves, retired_small)
        retired = CatalogItem.objects.get(pk=retired)
        retired_small = CatalogVariant.objects.get(pk=retired_small)
        for tampering, message in (
            ({"revision": 2}, "revision mismatch"),
            (
                {"catalog_item": masks, "catalog_variant": small, "variant_key": self.small},
                "belongs to the catalog item",
            ),
            ({"catalog_item": monitor}, "maps only to consumable stock"),
            ({"catalog_item": kit_bag}, "maps only to consumable stock"),
            ({"catalog_item": retired}, "names an active catalog item and variant"),
            (
                {"catalog_variant": retired_small, "variant_key": str(retired_small.pk)},
                "names an active catalog item and variant",
            ),
            ({"id": str(uuid4())}, "written only by its command"),
            ({"actor_user": self.supervisor}, "receipt attribution mismatch"),
        ):
            self.tampering = tampering
            with self.subTest(message=message):
                with (
                    mock.patch.object(InspectionItemCatalogMap.objects, "create", tamper),
                    self.assertRaisesRegex(DatabaseError, message),
                ):
                    self.map()
        self.assertFalse(InspectionItemCatalogMap.objects.exists())

    def test_the_rules_migration_refuses_to_reverse_while_mappings_exist(self):
        rules = importlib.import_module("cya.inventory.migrations.0040_item_catalog_map_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_map_rows(live_apps, editor)
        self.map()
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_map_rows(live_apps, editor)
