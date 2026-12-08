"""Per-process cache of published checklist content (issue #278 Part K step 3).

The cache must never change a resolution: cached and uncached resolutions are equal, what is in
force at an instant is still selected per call, a value read in a transaction is shared only
after that transaction commits, and a definition with no item requirement map row yet is read
again until it has one.
"""

from datetime import timedelta
from uuid import uuid4

from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cya.checklists import commands, published_cache
from cya.checklists.models import (
    ChecklistItemDef,
    ChecklistPublication,
    ChecklistTemplate,
    ItemRequirementMap,
)
from cya.checklists.overlay import resolve_checklist
from cya.checklists.tests.support import ChecklistCase
from cya.view_as.context import ViewAsContext, use as use_view_as


class _Rollback(Exception):
    pass


class PublishedCacheCase(ChecklistCase):
    def setUp(self):
        super().setUp()
        published_cache.clear()

    def tearDown(self):
        published_cache.clear()
        super().tearDown()

    def resolve_at(self, as_of, template=None, vehicle=None, recorded_before=None):
        return resolve_checklist(
            organization_id=str(self.org.pk),
            vehicle_id=str((vehicle or self.vehicles[0]).pk),
            template_id=str((template or self.template).pk),
            as_of=as_of,
            recorded_before=recorded_before,
        )

    def uncached(self, as_of, **kwargs):
        with published_cache.disabled():
            return self.resolve_at(as_of, **kwargs)


class CacheEqualityTests(PublishedCacheCase):
    def test_a_cached_resolution_equals_an_uncached_one(self):
        version_id = self.published_version()
        override = commands.save_override_draft(
            vehicle_id=str(self.vehicles[0].pk),
            template_version_id=version_id,
            entries=[
                {"item_id": str(self.siren.pk), "action": "REMOVE"},
                {
                    "item_id": str(self.suction.pk),
                    "action": "REPLACE",
                    "definition": self.spec(self.suction, 15, instructions="Override."),
                },
            ],
            **self.context(),
        ).body["override_version_id"]
        commands.publish_override_version(override_version_id=override, **self.context())
        as_of = timezone.now()
        expected = self.uncached(as_of)
        self.assertEqual(len(published_cache.version_requirements), 0)
        first = self.resolve_at(as_of)  # fills the cache (autocommit)
        self.assertEqual(len(published_cache.version_requirements), 1)
        second = self.resolve_at(as_of)  # served from it
        self.assertEqual(first, expected)
        self.assertEqual(second, expected)
        # Another vehicle has no override: its own key, its own slots.
        self.assertEqual(
            self.resolve_at(as_of, vehicle=self.vehicles[1]),
            self.uncached(as_of, vehicle=self.vehicles[1]),
        )

    def test_a_view_as_cache_miss_resolves_without_populating_shared_caches(self):
        self.published_version()
        context = ViewAsContext(
            access_id="00000000-0000-4000-8000-000000000010",
            administrator_id="00000000-0000-4000-8000-000000000011",
            target_user_id="00000000-0000-4000-8000-000000000012",
            agency_id=str(self.org.pk),
        )

        with use_view_as(context):
            resolved = self.resolve_at(timezone.now())

        self.assertTrue(resolved.items)
        self.assertEqual([len(cache) for cache in published_cache._CACHES], [0, 0, 0, 0])

    def test_cached_values_are_immutable(self):
        self.published_version()
        self.resolve_at(timezone.now())
        (cached,) = published_cache.version_requirements._data.values()
        self.assertIsInstance(cached, tuple)
        resolved = self.resolve_at(timezone.now())
        self.assertIsInstance(resolved.items, tuple)

    def test_a_warm_resolution_reads_fewer_rows(self):
        self.published_version()
        as_of = timezone.now()
        with CaptureQueriesContext(connection) as cold:
            self.resolve_at(as_of)
        with CaptureQueriesContext(connection) as warm:
            self.resolve_at(as_of)
        # The version's definitions are no longer read; the governing selection still is.
        self.assertLessEqual(len(warm), len(cold) - 1)
        self.assertFalse(any("checklist_item_def" in q["sql"] for q in warm.captured_queries))
        self.assertTrue(any("checklist_publication" in q["sql"] for q in warm.captured_queries))


class CommitBoundaryTests(PublishedCacheCase):
    def test_a_value_is_shared_only_when_its_transaction_commits(self):
        self.published_version()
        with transaction.atomic():
            self.resolve_at(timezone.now())
            self.assertEqual(len(published_cache.version_requirements), 0)
        self.assertEqual(len(published_cache.version_requirements), 1)

    def test_a_rolled_back_savepoint_leaves_nothing_behind(self):
        with transaction.atomic():
            with self.assertRaises(_Rollback), transaction.atomic():
                published_cache.remember(published_cache.version_placements, [("k", "old")])
                raise _Rollback
            published_cache.remember(published_cache.version_placements, [("k2", "new")])
        self.assertIsNone(published_cache.lookup(published_cache.version_placements, "k"))
        self.assertEqual(published_cache.lookup(published_cache.version_placements, "k2"), "new")

    def test_a_publication_rolled_back_and_republished_serves_the_new_content(self):
        # The same version id published in a savepoint that rolls back, edited as a draft
        # again and published once more in the same transaction (Codex review 7246156623).
        # A real publication of another template lends a CHECKLIST_PUBLISH receipt to the
        # hand-written publication rows below (the insert trigger checks its attribution).
        other = ChecklistTemplate.objects.create(organization=self.org, label="Synthetic other")
        lender = commands.save_template_draft(
            template_id=str(other.pk), items=self.base_items(), **self.context()
        ).body["version_id"]
        self.publish(lender)
        receipt = ChecklistPublication.objects.get(checklist_version_id=lender)
        version_id = self.draft()
        start = receipt.recorded_at  # not retroactive: effective no earlier than recorded

        def publish_by_hand():
            return ChecklistPublication.objects.create(
                organization=self.org,
                command_id=receipt.command_id,
                recorded_at=receipt.recorded_at,
                actor_user_id=receipt.actor_user_id,
                actor_roles_at_time=receipt.actor_roles_at_time,
                checklist_version_id=version_id,
                effective_at=start,
            )

        suction = ChecklistItemDef.objects.get(
            checklist_version_id=version_id, item_id=self.suction.pk
        )
        with transaction.atomic():
            with self.assertRaises(_Rollback), transaction.atomic():
                publish_by_hand()
                resolved = self.resolve_at(timezone.now())
                self.assertEqual(
                    {i.requirement.instructions for i in resolved.items}, {"Synthetic."}
                )
                raise _Rollback
            ChecklistItemDef.objects.filter(pk=suction.pk).update(instructions="Edited draft.")
            publish_by_hand()
            again = self.resolve_at(timezone.now())
        texts = {i.requirement.item_id: i.requirement.instructions for i in again.items}
        self.assertEqual(texts[str(self.suction.pk)], "Edited draft.")
        after = self.resolve_at(timezone.now())  # from the committed cache
        self.assertEqual(
            {i.requirement.item_id: i.requirement.instructions for i in after.items}, texts
        )
        (cached,) = published_cache.version_requirements._data.values()
        self.assertIn("Edited draft.", {r.instructions for r in cached})


class ItemRequirementCacheTests(PublishedCacheCase):
    def setUp(self):
        super().setUp()
        self.record_cutover()
        self.vehicle = self.vehicles[0]
        self.checklist = self.vehicle_checklist(label="Synthetic checklist A")
        self.cabinet_row = str(self.own_row(self.cabinet, self.vehicle).pk)

    def masks_spec(self, quantity):
        return self.spec(
            self.masks,
            20,
            kind="QUANTITY",
            expected_quantity=quantity,
            compartment_id=self.cabinet_row,
        )

    def quantity(self, resolved):
        (masks,) = [i for i in resolved.items if i.requirement.item_id == str(self.masks.pk)]
        return masks.requirement.expected_quantity, masks.requirement.item_requirement_version_id

    def test_each_instant_selects_its_own_requirement_version(self):
        self.record_item_cutover()
        self.publish_checklist(self.checklist, [self.masks_spec(6)])
        between = timezone.now()
        later = timezone.now() + timedelta(days=2)
        self.publish_checklist(self.checklist, [self.masks_spec(8)], effective_at=later)
        now = timezone.now()
        six, first = self.quantity(self.resolve_at(now, template=self.checklist))
        eight, second = self.quantity(
            self.resolve_at(later + timedelta(hours=1), template=self.checklist)
        )
        self.assertEqual((six, eight), (6, 8))
        self.assertNotEqual(first, second)
        # recorded_before excludes the later requirement version even at the later instant.
        still_six, version = self.quantity(
            self.resolve_at(
                later + timedelta(hours=1),
                template=self.checklist,
                recorded_before=between,
            )
        )
        self.assertEqual((still_six, version), (6, first))
        for as_of in (now, later + timedelta(hours=1)):
            self.assertEqual(
                self.resolve_at(as_of, template=self.checklist),
                self.uncached(as_of, template=self.checklist),
            )

    def test_a_row_without_a_map_row_is_read_again_until_it_has_one(self):
        version_id = self.publish_checklist(self.checklist, [self.masks_spec(6)])
        self.assertFalse(
            ItemRequirementMap.objects.filter(checklist_version_id=version_id).exists()
        )
        self.assertIsNone(
            self.quantity(self.resolve_at(timezone.now(), template=self.checklist))[1]
        )
        self.assertEqual(len(published_cache.item_requirement_map), 0)
        from cya.checklists.item_requirement_cutover import migrate_item_requirements

        migrate_item_requirements(
            organization_id=str(self.org.pk),
            actor_id=str(self.admin.pk),
            operation_id=str(uuid4()),
        )
        quantity, version = self.quantity(self.resolve_at(timezone.now(), template=self.checklist))
        self.assertEqual(quantity, 6)
        self.assertIsNotNone(version)
        self.assertEqual(len(published_cache.item_requirement_map), 1)
