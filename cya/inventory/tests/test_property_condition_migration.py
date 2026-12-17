"""Migration 0054 on a populated database: every asset starts with no condition (SPEC 10.13
PROP-12; issue #617 part A).

The owner decided on 17 December 2026 (PR #697) that 0054 does not map the old free-text
``condition`` onto the seeded values and writes no migration-time asset events: existing assets
start with no condition recorded, and the old text stays only in their event snapshots. These
tests build assets as the schema before 0054 stored them, one with a seeded name and one with
other text, each with its CREATED event, then migrate forward and check that result.
"""

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import tag

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt
from cya.inventory import property as assets
from cya.inventory.models import PropertyAsset, PropertyAssetEvent, PropertyCondition
from cya.inventory.tests.test_property import ASSET, PropertyCase

BEFORE = [("cya_inventory", "0053_stock_hold_rules")]


def _migrate(targets):
    """Migrate to ``targets`` and return the historical apps there."""
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


def _latest():
    return MigrationExecutor(connection).loader.graph.leaf_nodes()


# Day-to-day runs may skip these slow tests; handoff and CI run them (issue #158).
@tag("migration_rollback")
class ConditionMigrationTests(PropertyCase):
    def legacy_asset(self, apps, tag, condition):
        """Create an asset and its CREATED event as the schema at 0051 stored them, under a
        create receipt naming it (the database rules there require each)."""
        asset_model = apps.get_model("cya_inventory", "PropertyAsset")
        event_model = apps.get_model("cya_inventory", "PropertyAssetEvent")
        asset_id = new_id()
        values = {**ASSET, "asset_tag": tag, "serial_number": f"SN-{tag}"}
        with transaction.atomic():
            receipt = append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type="PROPERTY_ASSET_CREATE",
                request_digest="0" * 64,
                response_status=200,
                response_body={"asset_id": asset_id},
                correlation_id=new_id(),
            )
            asset_model.objects.create(
                id=asset_id,
                organization_id=self.org.pk,
                item_id=self.item_id,
                home_location_id=self.station,
                location_id=self.station,
                condition=condition,
                **values,
            )
            event_model.objects.create(
                id=new_id(),
                organization_id=self.org.pk,
                asset_id=asset_id,
                command_id=receipt.pk,
                actor_user_id=self.admin.pk,
                actor_roles_at_time=["ADMINISTRATOR"],
                actor_custom_roles_at_time=[],
                sequence=1,
                event_type="CREATED",
                status="IN_SERVICE",
                home_location_id=self.station,
                location_id=self.station,
                snapshot={
                    **values,
                    "item_id": str(self.item_id),
                    "variant_id": None,
                    "barcode": None,
                    "acquired_on": None,
                    "condition": condition,
                    "revision": 1,
                },
                recorded_at=receipt.recorded_at,
            )
        return asset_id

    def test_assets_start_with_no_condition_and_keep_their_old_text(self):
        apps = _migrate(BEFORE)
        try:
            seeded_name = self.legacy_asset(apps, "A-200", "Damaged")
            other_text = self.legacy_asset(apps, "A-201", "Dent on the left side")
        finally:
            _migrate(_latest())
        for asset_id, text in ((seeded_name, "Damaged"), (other_text, "Dent on the left side")):
            with self.subTest(text=text):
                self.assertIsNone(PropertyAsset.objects.get(pk=asset_id).condition_id)
                events = PropertyAssetEvent.objects.filter(asset_id=asset_id)
                self.assertEqual(list(events.values_list("event_type", flat=True)), ["CREATED"])
                created = events.get()
                self.assertEqual(created.snapshot["condition"], text)
                self.assertIsNone(created.condition_id)
        seeds = PropertyCondition.objects.filter(organization=self.org)
        self.assertEqual(
            sorted(seeds.values_list("seed_key", flat=True)),
            ["DAMAGED", "FAIR", "GOOD", "UNSERVICEABLE"],
        )

    def test_a_migrated_asset_takes_its_first_condition_by_command(self):
        apps = _migrate(BEFORE)
        try:
            asset_id = self.legacy_asset(apps, "A-202", "Fair")
        finally:
            _migrate(_latest())
        good = str(PropertyCondition.objects.get(organization=self.org, seed_key="GOOD").pk)
        self.invoke(assets.set_condition, asset_id=asset_id, revision=1, condition_id=good)
        row = PropertyAsset.objects.get(pk=asset_id)
        self.assertEqual((str(row.condition_id), row.revision), (good, 2))
        events = PropertyAssetEvent.objects.filter(asset_id=asset_id).order_by("sequence")
        self.assertEqual(
            list(events.values_list("event_type", flat=True)), ["CREATED", "CONDITION_CHANGED"]
        )
        self.assertEqual(events.first().snapshot["condition"], "Fair")

    def test_the_round_trip_restores_each_schemas_asset_triggers(self):
        # 0055's reverse drops its triggers and 0054's restores 0043's once the text column is
        # back (PR #697 host gate): both directions leave every trigger valid for its columns.
        names = ("cya_property_asset_evt_bi", "cya_property_asset_bu")
        latest = self.asset_triggers(names)
        try:
            _migrate(BEFORE)
            before = self.asset_triggers(names)
            self.assertEqual(set(before), set(names))
            # 0055's keys on the asset tables leave no index behind to block the next forward run.
            self.assertEqual(self.condition_key_indexes(), [])
            for name in names:
                self.assertNotEqual(before[name], latest[name])
        finally:
            _migrate(_latest())
        self.assertEqual(self.asset_triggers(names), latest)

    def condition_key_indexes(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT DISTINCT TABLE_NAME, INDEX_NAME FROM information_schema.STATISTICS"
                " WHERE TABLE_SCHEMA = DATABASE() AND INDEX_NAME IN (%s, %s)",
                ["cya_property_asset_cond_org_fk", "cya_property_asset_evt_cond_org_fk"],
            )
            return list(cursor.fetchall())

    def asset_triggers(self, names):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TRIGGER_NAME, ACTION_STATEMENT FROM information_schema.TRIGGERS"
                " WHERE TRIGGER_SCHEMA = DATABASE() AND TRIGGER_NAME IN (%s, %s)",
                list(names),
            )
            return dict(cursor.fetchall())
