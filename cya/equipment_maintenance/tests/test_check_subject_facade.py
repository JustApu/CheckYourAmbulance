from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from cya.core.audit_commands import Actor
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.vehicle_checks import facade


class EquipmentCheckSubjectFacadeTests(SimpleTestCase):
    def test_equipment_only_subject_works_without_a_vehicle(self):
        asset_id = "04b27c27-e278-4871-93d7-8b880b21f993"
        actor = Actor(user=SimpleNamespace(pk="user-id"), roles=("CREW",))

        def equipment_only_subscription(module):
            return module == EQUIPMENT_MAINTENANCE

        with (
            patch(
                "cya.vehicle_checks.facade.module_is_subscribed",
                side_effect=equipment_only_subscription,
            ) as subscribed,
            patch.object(facade, "_equipment_check_policy", None),
        ):
            subject = facade.equipment_check_subject(asset_id)
            self.assertEqual(subject.kind, "asset")
            self.assertEqual(subject.id, asset_id)
            self.assertFalse(facade.check_subject_permitted(subject, "record_check", actor))
            subscribed.assert_called_once_with(EQUIPMENT_MAINTENANCE)
