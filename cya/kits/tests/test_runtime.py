"""Actual runtime grants for kit tables against disposable MariaDB (issue 92, issue #129)."""

import io
import os
from datetime import timedelta
from unittest import skipUnless
from uuid import uuid4

from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from cya.authorization.roles import grant_initial_crew
from cya.checklists.models import Compartment, Item, KitInstance, Vehicle
from cya.kits.commands import add_kit_instance, record_kit_assignment
from cya.kits.definitions import (
    create_kit_definition,
    duplicate_kit_definition,
    publish_kit_definition_version,
    save_kit_definition_draft,
    set_kit_definition_active,
)
from cya.kits.kit_lists import publish_vehicle_kit_list, save_vehicle_kit_list_draft
from cya.kits.models import KitAssignmentEvent, KitInstanceDefinition, KitMovement
from cya.tests import test_audit_runtime_db as runtime_tests


def ids():
    return {
        "operation_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "request_attempt_id": str(uuid4()),
    }


@skipUnless(os.environ.get("CYA_DB_SECURITY_TESTS") == "1", "requires disposable DBA principal")
class KitRuntimeTests(TransactionTestCase):
    runtime = runtime_tests.RuntimePrivilegeTests.runtime
    drop_account = runtime_tests.RuntimePrivilegeTests.drop_account

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)
        super().tearDown()

    def setUp(self):
        runtime_tests.RuntimePrivilegeTests.setUp(self)
        with transaction.atomic():
            grant_initial_crew(user=self.user, command_id=str(uuid4()))
        call_command(
            "bootstrap_administrator",
            organization=self.org.pk,
            user=self.user.pk,
            stdout=io.StringIO(),
        )
        self.context = {"organization_id": str(self.org.pk), "actor_id": str(self.user.pk)}
        slot = str(uuid4())
        self.vehicles = [
            Vehicle.objects.create(organization=self.org, display_name=f"Synthetic {n}")
            for n in ("A", "B")
        ]
        self.cabinets = [
            Compartment.objects.create(
                organization=self.org,
                vehicle=v,
                stable_slot_id=slot,
                revision=1,
                label="Synthetic cabinet",
                effective_at=timezone.now() - timedelta(days=1),
            )
            for v in self.vehicles
        ]
        call_command("audit_runtime_grants", user=self.username, host="%", stdout=io.StringIO())

    def test_runtime_adds_and_moves_a_kit_but_cannot_rewrite_its_history(self):
        with self.runtime() as wrapper:
            added = add_kit_instance(
                label="Synthetic kit",
                vehicle_id=str(self.vehicles[0].pk),
                compartment_id=str(self.cabinets[0].pk),
                **self.context,
                **ids(),
            )
            record_kit_assignment(
                kit_id=added.body["kit_id"],
                active=True,
                vehicle_id=str(self.vehicles[1].pk),
                compartment_id=str(self.cabinets[1].pk),
                note="Synthetic move note",
                **self.context,
                **ids(),
            )
            self.assertEqual(KitAssignmentEvent.objects.count(), 2)
            self.assertEqual(KitMovement.objects.get().note, "Synthetic move note")
            self.assertEqual(KitInstance.objects.get().vehicle_id, self.vehicles[1].pk)
            for sql in (
                "UPDATE kit_assignment_event SET active=active",
                "DELETE FROM kit_assignment_event",
                "TRUNCATE TABLE kit_assignment_event",
                "ALTER TABLE kit_assignment_event ADD COLUMN unsafe INT",
                "UPDATE kit_movement SET note=note",
                "DELETE FROM kit_movement",
                "TRUNCATE TABLE kit_movement",
                "DELETE FROM kit_instance",
            ):
                with (
                    self.subTest(sql=sql),
                    self.assertRaises(DatabaseError) as caught,
                    wrapper.cursor() as cursor,
                ):
                    cursor.execute(sql)
                self.assertEqual(caught.exception.args[0], 1142)

    def test_runtime_manages_kit_definitions_but_cannot_rewrite_published_ones(self):
        item = Item.objects.create(organization=self.org, label="Synthetic masks")
        contents = [
            {
                "item_id": str(item.pk),
                "display_order": 1,
                "kind": "QUANTITY",
                "expected_quantity": 6,
                "allowed_outcomes": ["PASSED", "FAILED"],
                "expiration_tracked": True,
            }
        ]
        with self.runtime() as wrapper:
            definition_id = create_kit_definition(
                key="synthetic-kit", label="Synthetic kit", **self.context, **ids()
            ).body["definition_id"]
            version_id = save_kit_definition_draft(
                definition_id=definition_id, contents=contents, **self.context, **ids()
            ).body["version_id"]
            publish_kit_definition_version(version_id=version_id, **self.context, **ids())
            duplicate_kit_definition(
                source_version_id=version_id,
                key="synthetic-kit-b",
                label="Synthetic kit B",
                **self.context,
                **ids(),
            )
            add_kit_instance(
                label="Synthetic kit 1",
                vehicle_id=str(self.vehicles[0].pk),
                compartment_id=str(self.cabinets[0].pk),
                definition_id=definition_id,
                **self.context,
                **ids(),
            )
            set_kit_definition_active(
                definition_id=definition_id, active=False, **self.context, **ids()
            )
            self.assertEqual(KitInstanceDefinition.objects.count(), 1)
            # 1142: no privilege; 1644: a trigger refused the change.
            for sql, code in (
                ("UPDATE kit_definition_item SET expected_quantity=1", 1142),
                ("DELETE FROM kit_definition_item", 1142),
                ("UPDATE kit_definition_version SET revision=revision", 1142),
                ("DELETE FROM kit_definition_publication", 1142),
                ("UPDATE kit_instance_definition SET definition_id=definition_id", 1142),
                ("DELETE FROM kit_definition", 1142),
                ("UPDATE kit_definition SET `key`='renamed'", 1644),
            ):
                with (
                    self.subTest(sql=sql),
                    self.assertRaises(DatabaseError) as caught,
                    wrapper.cursor() as cursor,
                ):
                    cursor.execute(sql)
                self.assertEqual(caught.exception.args[0], code)

    def test_runtime_manages_vehicle_kit_lists_but_cannot_rewrite_published_ones(self):
        """Issue #129 part 4a: kit list drafts and publications through the runtime account."""
        with self.runtime() as wrapper:
            definition_id = create_kit_definition(
                key="synthetic-kit", label="Synthetic kit", **self.context, **ids()
            ).body["definition_id"]
            version_id = save_vehicle_kit_list_draft(
                vehicle_id=str(self.vehicles[0].pk),
                lines=[
                    {
                        "definition_id": definition_id,
                        "compartment_id": str(self.cabinets[0].pk),
                        "required_count": 2,
                        "display_order": 1,
                    }
                ],
                **self.context,
                **ids(),
            ).body["version_id"]
            publish_vehicle_kit_list(version_id=version_id, **self.context, **ids())
            # 1142: no privilege.
            for sql in (
                "UPDATE vehicle_kit_requirement SET required_count=1",
                "DELETE FROM vehicle_kit_requirement",
                "UPDATE vehicle_kit_list_version SET revision=revision",
                "DELETE FROM vehicle_kit_list_publication",
            ):
                with (
                    self.subTest(sql=sql),
                    self.assertRaises(DatabaseError) as caught,
                    wrapper.cursor() as cursor,
                ):
                    cursor.execute(sql)
                self.assertEqual(caught.exception.args[0], 1142)
