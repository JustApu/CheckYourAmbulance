"""Agency disposition reasons (SPEC 10.8 MOV-11, 10.5 IAZ-2; issue #594)."""

from io import StringIO

from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.inventory import disposition_reasons
from cya.inventory.models import InventoryDispositionReason, InventoryDispositionReasonEvent
from cya.inventory.tests.test_ledger import LedgerCase


class DispositionReasonCase(LedgerCase):
    def setUp(self):
        super().setUp()
        disposition_reasons.ensure_default_disposition_reasons(self.org.pk)

    def reason(self, seed_key):
        return InventoryDispositionReason.objects.get(organization=self.org, seed_key=seed_key)

    def add(self, name, sort_order="", actor=None):
        return self.invoke(
            disposition_reasons.create_disposition_reason,
            actor,
            values={"name": name, "sort_order": sort_order},
        ).body["reason_id"]

    def rename(self, reason_id, name, sort_order=None, actor=None):
        row = InventoryDispositionReason.objects.get(pk=reason_id)
        return self.invoke(
            disposition_reasons.update_disposition_reason,
            actor,
            reason_id=reason_id,
            revision=row.revision,
            values={
                "name": name,
                "sort_order": row.sort_order if sort_order is None else sort_order,
            },
        )

    def set_active(self, reason_id, active, actor=None):
        row = InventoryDispositionReason.objects.get(pk=reason_id)
        return self.invoke(
            disposition_reasons.set_disposition_reason_active,
            actor,
            reason_id=reason_id,
            revision=row.revision,
            active=active,
        )


class DispositionReasonTests(DispositionReasonCase):
    def test_the_four_defaults_are_seeded_once_and_carry_no_events(self):
        self.assertEqual(
            set(
                InventoryDispositionReason.objects.filter(organization=self.org).values_list(
                    "seed_key", flat=True
                )
            ),
            {"EXPIRED", "DAMAGED", "DISCARDED", "RETURNED_TO_SUPPLIER"},
        )
        self.assertEqual(disposition_reasons.ensure_default_disposition_reasons(self.org.pk), 0)
        self.assertFalse(InventoryDispositionReasonEvent.objects.exists())
        self.assertTrue(self.reason("RETURNED_TO_SUPPLIER").supplier_required)
        self.assertFalse(self.reason("DAMAGED").supplier_required)

    def test_a_new_organization_gets_the_defaults_idempotently(self):
        other = Organization.objects.create(name="Synthetic other", station_zone="UTC")
        self.assertEqual(disposition_reasons.ensure_default_disposition_reasons(other.pk), 4)
        self.assertEqual(disposition_reasons.ensure_default_disposition_reasons(other.pk), 0)
        self.assertEqual(InventoryDispositionReason.objects.filter(organization=other).count(), 4)

    def test_create_rename_reorder_and_deactivate_are_audited(self):
        reason_id = self.add("Donated to training", 50)
        row = InventoryDispositionReason.objects.get(pk=reason_id)
        self.assertEqual(
            (row.name, row.sort_order, row.active, row.revision),
            (
                "Donated to training",
                50,
                True,
                1,
            ),
        )
        event = InventoryDispositionReasonEvent.objects.get(reason_id=reason_id)
        self.assertEqual(event.event_type, "CREATED")
        self.assertEqual(event.snapshot, disposition_reasons.snapshot(row))
        self.assertEqual(event.snapshot["name_key"], row.name_key)
        self.assertTrue(
            AuditEvent.objects.filter(
                target_type="INVENTORY_DISPOSITION_REASON", target_id=reason_id
            ).exists()
        )
        self.rename(reason_id, "Training donation", 5)
        row.refresh_from_db()
        self.assertEqual((row.name, row.sort_order, row.revision), ("Training donation", 5, 2))
        self.set_active(reason_id, False)
        row.refresh_from_db()
        self.assertFalse(row.active)
        self.assertEqual(
            list(
                InventoryDispositionReasonEvent.objects.filter(reason_id=reason_id)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "UPDATED", "DEACTIVATED"],
        )

    def test_a_reason_is_never_deleted_by_orm_or_sql(self):
        seeded = self.reason("EXPIRED")
        with self.assertRaisesRegex(DatabaseError, "disposition reasons are never deleted"):
            with transaction.atomic():
                InventoryDispositionReason.objects.filter(pk=seeded.pk).delete()
        with self.assertRaisesRegex(DatabaseError, "disposition reasons are never deleted"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("DELETE FROM inventory_disposition_reason WHERE id=%s", [seeded.pk])
        self.assertTrue(InventoryDispositionReason.objects.filter(pk=seeded.pk).exists())

    def test_a_seeded_reason_can_be_renamed_reordered_and_deactivated(self):
        row = self.reason("EXPIRED")
        self.rename(row.pk, "Past date", 5)
        row.refresh_from_db()
        self.assertEqual((row.name, row.sort_order, row.revision), ("Past date", 5, 2))
        self.set_active(row.pk, False)
        row.refresh_from_db()
        self.assertEqual((row.active, row.revision), (False, 3))
        events = list(
            InventoryDispositionReasonEvent.objects.filter(reason=row).order_by("sequence")
        )
        self.assertEqual(
            [(event.sequence, event.event_type) for event in events],
            [(1, "UPDATED"), (2, "DEACTIVATED")],
        )
        self.assertEqual(events[-1].snapshot, disposition_reasons.snapshot(row))

    def test_reason_management_needs_inventory_settings_and_unique_names(self):
        with self.assertRaises(CommandDenied):
            self.invoke(
                disposition_reasons.create_disposition_reason,
                self.supervisor,
                values={"name": "Community event", "sort_order": ""},
            )
        reason_id = self.add("Community event")
        for name in ("Community event", " community event "):
            with self.subTest(name=name):
                self.assertEqual(
                    self.refusal(
                        disposition_reasons.create_disposition_reason,
                        values={"name": name, "sort_order": ""},
                    ),
                    "DISPOSITION_REASON_NAME_EXISTS",
                )
        self.assertEqual(
            self.refusal(
                disposition_reasons.update_disposition_reason,
                reason_id=reason_id,
                revision=1,
                values={"name": "Expired", "sort_order": 1},
            ),
            "DISPOSITION_REASON_NAME_EXISTS",
        )

    def test_a_row_name_key_must_match_the_latest_events_name_key(self):
        reason_id = self.add("Key bound reason")
        self.rename(reason_id, "Key bound renamed")
        row = InventoryDispositionReason.objects.get(pk=reason_id)
        with transaction.atomic():
            receipt = append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type="INVENTORY_DISPOSITION_REASON_UPDATE",
                request_digest="0" * 64,
                response_status=200,
                response_body={"reason_id": reason_id},
                correlation_id=new_id(),
            )
            row.name_key = "event key"
            row.revision += 1
            InventoryDispositionReasonEvent.objects.create(
                organization=self.org,
                reason=row,
                command=receipt,
                actor_user=self.admin,
                actor_roles_at_time=[],
                actor_custom_roles_at_time=[],
                sequence=3,
                event_type="UPDATED",
                snapshot=disposition_reasons.snapshot(row),
                recorded_at=receipt.recorded_at,
            )
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "disposition reason change needs its event"),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "UPDATE inventory_disposition_reason SET name_key=%s, revision=%s WHERE id=%s",
                ["forged key", row.revision, reason_id],
            )
        self.assertNotEqual(
            InventoryDispositionReason.objects.get(pk=reason_id).name_key, "forged key"
        )


class CreateOrganizationDispositionReasonTests(TransactionTestCase):
    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def test_create_organization_seeds_reasons_once(self):
        call_command(
            "create_organization",
            name="Synthetic New Agency",
            time_zone="UTC",
            stdout=StringIO(),
        )
        organization = Organization.objects.get()
        self.assertEqual(
            InventoryDispositionReason.objects.filter(organization=organization).count(), 4
        )
        call_command(
            "create_organization",
            name="Synthetic New Agency",
            time_zone="UTC",
            stdout=StringIO(),
        )
        self.assertEqual(
            InventoryDispositionReason.objects.filter(organization=organization).count(), 4
        )
