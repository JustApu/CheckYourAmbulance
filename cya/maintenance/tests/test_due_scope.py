"""A shared due list reads only the subjects of its trusted maintenance scope (issue #812)."""

from datetime import UTC, date, datetime
from unittest.mock import patch

from cya.maintenance import assets, rules
from cya.maintenance.due_list import due_items, rule_items
from cya.maintenance.rules import RuleText, Start
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.maintenance.tests.test_work import WorkCase
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)


class DueScopeTests(WorkCase):
    def setUp(self):
        super().setUp()
        modules = {INVENTORY, EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE}
        self.enterContext(test_agency_modules(modules))
        self.enterContext(test_agency_modules(modules, agency_id=str(self.org.pk)))
        created = assets.create_equipment_asset(
            values={"asset_tag": "SYN-DUE-1", "name": "Synthetic monitor"},
            **self.context(self.admin),
        )
        self.asset_id = created.body["asset_id"]
        created_rule = rules.create_rule(
            asset_id=self.asset_id,
            text=RuleText(name="Annual equipment service", time_amount=1, time_unit="years"),
            start=Start(date(2026, 1, 1)),
            **self.context(self.admin),
        )
        self.asset_rule_id = created_rule.body["rules"][0]["rule_id"]

    def test_due_and_rule_items_filter_each_subject_kind_before_name_resolution(self):
        snapshot = datetime(2026, 12, 15, 12, tzinfo=UTC)
        with (
            patch("cya.maintenance.due_list.current_readings", side_effect=AssertionError),
            patch("cya.maintenance.due_list.latest_readings", side_effect=AssertionError),
        ):
            asset_due = due_items(self.org, scope=ASSET_SCOPE, at=snapshot)
            asset_rules = rule_items(self.org, scope=ASSET_SCOPE)

        self.assertEqual([item.version.rule_id for item in asset_due], [self.asset_rule_id])
        self.assertEqual(
            (asset_due[0].scope, str(asset_due[0].subject.pk), asset_due[0].state),
            (ASSET_SCOPE, self.asset_id, "due_soon"),
        )
        self.assertEqual([item.version.rule_id for item in asset_rules], [self.asset_rule_id])

        vehicle_due = due_items(self.org, scope=VEHICLE_SCOPE, at=snapshot)
        vehicle_rules = rule_items(self.org, vehicle_ids={str(self.medic1.pk)})
        self.assertEqual([item.version.rule_id for item in vehicle_due], [self.oil])
        self.assertEqual([item.version.rule_id for item in vehicle_rules], [self.oil])
        self.assertTrue(all(item.scope == VEHICLE_SCOPE for item in vehicle_due))
