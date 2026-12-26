"""Stock dispositions (SPEC 10.8 MOV-3, MOV-11, 10.7 LED-5, CST-2; issue #594)."""

import datetime
import re
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory
from django.test.signals import template_rendered
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import disposition_reasons, dispositions, ledger, suppliers
from cya.inventory.disposition_views import (
    disposition_detail,
    disposition_list,
    disposition_new,
    disposition_reason_list,
)
from cya.inventory.models import (
    CatalogItem,
    InventoryDisposition,
    InventoryDispositionEvent,
    InventoryDispositionLine,
    InventoryDispositionPick,
    InventoryDispositionReason,
    LedgerLine,
    LedgerTransaction,
    StockBalance,
    Supplier,
)
from cya.inventory.tests.test_allocation import AllocationCase
from cya.routing.modules import INVENTORY, test_agency_modules


class DispositionCase(AllocationCase):
    def setUp(self):
        super().setUp()
        disposition_reasons.ensure_default_disposition_reasons(self.org.pk)
        self.reasons = {
            row.seed_key: row
            for row in InventoryDispositionReason.objects.filter(organization=self.org)
        }
        self.supplier = Supplier.objects.get(
            pk=self.invoke(
                suppliers.create_supplier,
                values={"name": "Synthetic disposal supplier"},
            ).body["supplier_id"]
        )

    def dline(self, quantity, picks=(), location_id=None, **extra):
        values = {
            "item_id": self.item_id,
            "location_id": location_id or self.shelf,
            "quantity": quantity,
            "picks": list(picks),
        }
        values.update(extra)
        return values

    def ddraft(self, lines, reason="DAMAGED", supplier_id=None, actor=None, **extra):
        header = {
            "reason_id": str(self.reasons[reason].pk),
            "supplier_id": supplier_id,
            **extra,
        }
        return self.invoke(
            dispositions.create_disposition, actor, header=header, lines=list(lines)
        ).body["disposition_id"]

    def update(
        self, disposition_id, lines, reason="DAMAGED", supplier_id=None, actor=None, **extra
    ):
        row = InventoryDisposition.objects.get(pk=disposition_id)
        header = {
            "reason_id": str(self.reasons[reason].pk),
            "supplier_id": supplier_id,
            **extra,
        }
        return self.invoke(
            dispositions.update_disposition,
            actor,
            disposition_id=disposition_id,
            revision=row.revision,
            header=header,
            lines=list(lines),
        )

    def add_reason(self, name):
        with test_agency_modules({INVENTORY}):
            return disposition_reasons.create_disposition_reason(
                values={"name": name, "sort_order": ""}, **self.context(self.admin)
            ).body["reason_id"]

    def submit(self, disposition_id, actor=None):
        row = InventoryDisposition.objects.get(pk=disposition_id)
        return self.invoke(
            dispositions.post_disposition,
            actor,
            disposition_id=disposition_id,
            revision=row.revision,
        ).body

    def discard(self, disposition_id, actor=None):
        row = InventoryDisposition.objects.get(pk=disposition_id)
        return self.invoke(
            dispositions.discard_disposition,
            actor,
            disposition_id=disposition_id,
            revision=row.revision,
        ).body

    def lines_of(self, disposition_id):
        return list(
            InventoryDispositionLine.objects.filter(disposition_id=disposition_id).order_by(
                "line_number"
            )
        )

    def stock(self, quantity=5, **extra):
        self.post("RECEIPT", [self.line(self.shelf, quantity, **extra)])
        return self.group(
            **{key: extra[key] for key in ("lot", "expiry", "variant_id") if key in extra}
        )

    def suggested(self, quantity, **extra):
        return self.picks(self.suggest(quantity, operation="DISPOSITION", **extra))

    def pick(self, group, quantity):
        return {"balance_id": str(group.pk), "quantity": quantity}


class DispositionCommandTests(DispositionCase):
    def test_a_draft_holds_nothing_and_posting_removes_exactly_the_picks(self):
        group = self.stock(10)
        draft = self.ddraft([self.dline(4, self.suggested(4))])
        row = InventoryDisposition.objects.get(pk=draft)
        self.assertEqual((row.status, row.revision), ("DRAFT", 1))
        self.assertEqual(self.balance(self.shelf), 10)
        self.assertFalse(LedgerTransaction.objects.filter(transaction_type="DISPOSITION").exists())
        self.assertEqual(
            list(
                InventoryDispositionEvent.objects.filter(disposition_id=draft)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED"],
        )
        self.assertTrue(
            AuditEvent.objects.filter(target_type="INVENTORY_DISPOSITION", target_id=draft).exists()
        )

        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            body = dispositions.post_disposition(disposition_id=draft, revision=1, **context).body
        row.refresh_from_db()
        self.assertEqual((row.status, row.revision), ("POSTED", 2))
        self.assertEqual(str(row.posted_transaction_id), body["transaction_id"])
        self.assertEqual(self.balance(self.shelf), 6)
        txn = row.posted_transaction
        self.assertEqual((txn.transaction_type, txn.reason), ("DISPOSITION", "Damaged"))
        self.assertEqual(txn.recorded_at, row.posted_at)
        (ledger_line,) = LedgerLine.objects.filter(ledger_transaction=txn)
        self.assertEqual((ledger_line.balance_id, ledger_line.base_quantity), (group.pk, -4))
        (line,) = self.lines_of(draft)
        self.assertEqual((line.removed, line.base_quantity), (4, 4))
        (pick,) = InventoryDispositionPick.objects.filter(line=line)
        self.assertEqual((pick.balance_id, pick.quantity, pick.removed), (group.pk, 4, 4))
        self.assertEqual(
            list(
                InventoryDispositionEvent.objects.filter(disposition_id=draft)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "POSTED"],
        )

        with test_agency_modules({INVENTORY}):
            again = dispositions.post_disposition(disposition_id=draft, revision=1, **context)
        self.assertEqual(again.body, body)
        self.assertEqual(self.balance(self.shelf), 6)
        self.assertEqual(
            LedgerTransaction.objects.filter(transaction_type="DISPOSITION").count(), 1
        )

    def test_editing_and_discarding_use_revisions_and_keep_history(self):
        self.stock(5)
        draft = self.ddraft([self.dline(2, self.suggested(2))], reason="EXPIRED")
        self.update(draft, [self.dline(3, self.suggested(3))], reason="DAMAGED")
        row = InventoryDisposition.objects.get(pk=draft)
        self.assertEqual((row.status, row.revision), ("DRAFT", 2))
        self.assertEqual(row.reason, self.reasons["DAMAGED"])
        self.assertEqual(self.lines_of(draft)[0].quantity, 3)
        self.discard(draft)
        row.refresh_from_db()
        self.assertEqual((row.status, row.revision), ("DISCARDED", 3))
        self.assertEqual(
            list(
                InventoryDispositionEvent.objects.filter(disposition_id=draft)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "UPDATED", "DISCARDED"],
        )
        self.assertEqual(
            self.refusal(
                dispositions.update_disposition,
                disposition_id=draft,
                revision=3,
                header={
                    "reason_id": str(self.reasons["DAMAGED"].pk),
                    "supplier_id": None,
                },
                lines=[],
            ),
            "DISPOSITION_NOT_DRAFT",
        )
        self.assertEqual(
            LedgerTransaction.objects.filter(transaction_type="DISPOSITION").count(), 0
        )

    def test_picks_must_be_complete_unique_and_within_the_groups(self):
        group = self.stock(5)
        pick = self.pick(group, 2)
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={
                    "reason_id": str(self.reasons["DAMAGED"].pk),
                    "supplier_id": None,
                },
                lines=[self.dline(2)],
            ),
            "SELECTION_REQUIRED",
        )
        for line, reason in (
            (self.dline(3, [pick]), "SELECTION_SHORT"),
            (self.dline(1, [self.pick(group, 2)]), "SELECTION_EXCEEDS_REQUEST"),
            (self.dline(6, [self.pick(group, 6)]), "INSUFFICIENT_STOCK"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(
                    self.refusal(
                        dispositions.create_disposition,
                        header={
                            "reason_id": str(self.reasons["DAMAGED"].pk),
                            "supplier_id": None,
                        },
                        lines=[line],
                    ),
                    reason,
                )
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={
                    "reason_id": str(self.reasons["DAMAGED"].pk),
                    "supplier_id": None,
                },
                lines=[
                    self.dline(1, [self.pick(group, 1)]),
                    self.dline(1, [self.pick(group, 1)]),
                ],
            ),
            "DUPLICATE_STOCK_GROUP",
        )
        self.assertFalse(InventoryDisposition.objects.exists())

    def test_supplier_return_requires_and_records_its_supplier(self):
        self.stock(3)
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={
                    "reason_id": str(self.reasons["RETURNED_TO_SUPPLIER"].pk),
                    "supplier_id": None,
                },
                lines=[self.dline(1, self.suggested(1))],
            ),
            "SUPPLIER_REQUIRED",
        )
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={
                    "reason_id": str(self.reasons["DAMAGED"].pk),
                    "supplier_id": str(self.supplier.pk),
                },
                lines=[self.dline(1, self.suggested(1))],
            ),
            "SUPPLIER_NOT_ALLOWED",
        )
        draft = self.ddraft(
            [self.dline(1, self.suggested(1))],
            reason="RETURNED_TO_SUPPLIER",
            supplier_id=str(self.supplier.pk),
        )
        body = self.submit(draft)
        row = InventoryDisposition.objects.get(pk=draft)
        self.assertEqual(row.supplier_id, self.supplier.pk)
        self.assertIn(self.supplier.name, row.posted_transaction.reason)
        event = InventoryDispositionEvent.objects.get(disposition_id=draft, event_type="POSTED")
        self.assertEqual(event.snapshot["supplier_id"], str(self.supplier.pk))
        self.assertEqual(event.snapshot["supplier_name"], self.supplier.name)
        self.assertEqual(body["transaction_id"], str(row.posted_transaction_id))

    def test_expired_quarantine_and_held_stock_can_be_disposed_but_not_in_transit(self):
        expired = self.expired_on_shelf()
        expired_group = self.group(lot=expired["lot"], expiry=expired["expiry"])
        draft = self.ddraft([self.dline(1, [self.pick(expired_group, 1)])], reason="EXPIRED")
        self.submit(draft)
        self.assertEqual(self.balance(self.shelf, lot=expired["lot"], expiry=expired["expiry"]), 2)

        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        self.post("RECEIPT", [self.line(quarantine, 2, lot="Q")])
        quarantined = self.group(location_id=quarantine, lot="Q")
        draft = self.ddraft([self.dline(1, [self.pick(quarantined, 1)], location_id=quarantine)])
        self.submit(draft)
        self.assertEqual(self.balance(quarantine, lot="Q"), 1)

        held = self.stock(2, lot="HELD")
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("HELD",)):
            draft = self.ddraft([self.dline(1, [self.pick(held, 1)])])
            self.submit(draft)
        self.assertEqual(self.balance(self.shelf, lot="HELD"), 1)

        transit = self.stock(2, lot="TRANSIT")
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("IN_TRANSIT",)):
            self.assertEqual(
                self.refusal(
                    dispositions.create_disposition,
                    header={
                        "reason_id": str(self.reasons["DAMAGED"].pk),
                        "supplier_id": None,
                    },
                    lines=[self.dline(1, [self.pick(transit, 1)])],
                ),
                "LOCATION_NOT_POSTABLE",
            )

    def test_posting_refuses_a_shrunken_group_or_one_that_becomes_unusable(self):
        group = self.stock(5)
        draft = self.ddraft([self.dline(4, [self.pick(group, 4)])])
        self.post("WITHDRAWAL", [self.line(self.shelf, 3)])
        self.assertEqual(
            self.refusal(
                dispositions.post_disposition,
                disposition_id=draft,
                revision=1,
            ),
            "INSUFFICIENT_STOCK",
        )
        other = self.stock(3, lot="OTHER")
        draft = self.ddraft([self.dline(2, [self.pick(other, 2)])])
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("IN_TRANSIT",)):
            self.assertEqual(
                self.refusal(
                    dispositions.post_disposition,
                    disposition_id=draft,
                    revision=1,
                ),
                "LOCATION_NOT_POSTABLE",
            )

    def test_reason_deactivation_does_not_strand_an_existing_draft(self):
        self.stock(2)
        reason_id = self.add_reason("Temporary")
        draft = self.ddraft([self.dline(1, self.suggested(1))])
        row = InventoryDisposition.objects.get(pk=draft)
        self.invoke(
            dispositions.update_disposition,
            disposition_id=draft,
            revision=row.revision,
            header={"reason_id": reason_id, "supplier_id": None, "notes": ""},
            lines=[self.dline(1, self.suggested(1))],
        )
        with test_agency_modules({INVENTORY}):
            disposition_reasons.set_disposition_reason_active(
                reason_id=reason_id,
                revision=InventoryDispositionReason.objects.get(pk=reason_id).revision,
                active=False,
                **self.context(self.admin),
            )
        self.submit(draft)
        self.assertEqual(InventoryDisposition.objects.get(pk=draft).status, "POSTED")

    def add_reason(self, name):
        with test_agency_modules({INVENTORY}):
            return disposition_reasons.create_disposition_reason(
                values={"name": name, "sort_order": ""}, **self.context(self.admin)
            ).body["reason_id"]


class DispositionPermissionTests(DispositionCase):
    def test_adjust_and_view_stock_are_both_needed_at_each_line_location(self):
        self.stock(3)
        line = self.dline(1, self.suggested(1))
        with self.assertRaises(CommandDenied):
            self.ddraft([line], actor=self.supervisor)
        self.allow("adjust", self.shelf)
        with self.assertRaises(CommandDenied):
            self.ddraft([line], actor=self.supervisor)
        self.allow("view_stock", self.shelf)
        draft = self.ddraft([line], actor=self.supervisor)
        self.assertTrue(InventoryDisposition.objects.filter(pk=draft).exists())

    def test_cross_tenant_reason_supplier_item_and_disposition_are_not_found(self):
        other = Organization.objects.create(name="Other synthetic", station_zone="UTC")
        disposition_reasons.ensure_default_disposition_reasons(other.pk)
        foreign_reason = InventoryDispositionReason.objects.get(
            organization=other, seed_key="DAMAGED"
        )
        foreign_user = User.objects.create(
            organization=other,
            idp_issuer="https://idp.example.test",
            idp_subject="foreign-disposition",
            email="foreign-disposition@example.test",
        )
        with (
            test_agency_modules({INVENTORY}, agency_id=str(other.pk)),
            mock.patch("cya.routing.modules.available", return_value=True),
            mock.patch.object(suppliers, "_require_catalog"),
        ):
            foreign_supplier_id = suppliers.create_supplier(
                values={"name": "Foreign supplier"},
                organization_id=str(other.pk),
                actor_id=str(foreign_user.pk),
                operation_id=str(uuid4()),
                correlation_id=str(uuid4()),
                request_attempt_id=str(uuid4()),
            ).body["supplier_id"]
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={"reason_id": str(foreign_reason.pk), "supplier_id": None},
                lines=[],
            ),
            "DISPOSITION_REASON_NOT_FOUND",
        )
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={
                    "reason_id": str(self.reasons["RETURNED_TO_SUPPLIER"].pk),
                    "supplier_id": str(foreign_supplier_id),
                },
                lines=[],
            ),
            "SUPPLIER_NOT_FOUND",
        )
        self.stock(2)
        foreign_item = CatalogItem.objects.create(
            organization=other,
            internal_id="FOREIGN",
            name="Foreign synthetic item",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="OPTIONAL",
            expiry_policy="OPTIONAL",
        )
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={
                    "reason_id": str(self.reasons["DAMAGED"].pk),
                    "supplier_id": None,
                },
                lines=[self.dline(1, self.suggested(1), item_id=str(foreign_item.pk))],
            ),
            "CATALOG_ITEM_NOT_FOUND",
        )
        from cya.testing.dispositions import record_disposition

        foreign = record_disposition(organization=other, user=foreign_user, reason=foreign_reason)
        self.assertFalse(
            any(
                row.pk == foreign.pk
                for row in dispositions.visible_dispositions(self.admin, "DRAFT")
            )
        )

    def test_a_raw_header_insert_is_refused_without_its_command(self):
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a disposition starts with its command"),
        ):
            InventoryDisposition.objects.create(
                organization=self.org,
                reason=self.reasons["DAMAGED"],
                created_by=self.admin,
                created_at=timezone.now(),
            )
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a disposition starts with its command"),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "INSERT INTO inventory_disposition "
                "(id, organization_id, status, reason_id, notes, created_by_id, "
                "created_at, revision) VALUES (%s, %s, 'DRAFT', %s, '', %s, %s, 1)",
                [
                    str(uuid4()),
                    str(self.org.pk),
                    str(self.reasons["DAMAGED"].pk),
                    str(self.admin.pk),
                    timezone.now(),
                ],
            )
        # The receipt must name the same creator and instant, too.
        from cya.accounts.fields import new_id
        from cya.core.audit_repository import append_receipt

        for creator, recorded_at in (
            (self.supervisor, None),
            (self.admin, "different"),
        ):
            disposition_id = new_id()
            with transaction.atomic():
                receipt = append_receipt(
                    organization=self.org,
                    operation_id=new_id(),
                    actor_user=self.admin,
                    command_type="INVENTORY_DISPOSITION_CREATE",
                    request_digest="0" * 64,
                    response_status=200,
                    response_body={"disposition_id": disposition_id},
                    correlation_id=new_id(),
                )
                with (
                    transaction.atomic(),
                    self.assertRaisesRegex(DatabaseError, "a disposition starts with its command"),
                ):
                    InventoryDisposition.objects.create(
                        id=disposition_id,
                        organization=self.org,
                        reason=self.reasons["DAMAGED"],
                        created_by=creator,
                        created_at=(
                            receipt.recorded_at
                            if recorded_at is None
                            else receipt.recorded_at - datetime.timedelta(seconds=1)
                        ),
                    )

    def test_access_is_checked_before_reason_and_supplier_lookup(self):
        self.stock(1)
        with self.assertRaises(CommandDenied):
            self.invoke(
                dispositions.create_disposition,
                self.supervisor,
                header={
                    "reason_id": str(uuid4()),
                    "supplier_id": str(uuid4()),
                    "notes": "",
                },
                lines=[self.dline(1, self.suggested(1))],
            )

    def test_a_documents_picks_are_bounded_by_the_ledger_line_limit(self):
        picks = [{"balance_id": str(uuid4()), "quantity": 1} for _ in range(ledger.MAX_LINES + 1)]
        self.assertEqual(
            self.refusal(
                dispositions.create_disposition,
                header={
                    "reason_id": str(self.reasons["DAMAGED"].pk),
                    "supplier_id": None,
                },
                lines=[self.dline(1, picks[:51]), self.dline(1, picks[51:])],
            ),
            "INVALID_PICKS",
        )

    def test_a_post_needs_a_line(self):
        draft = self.ddraft([])
        self.assertEqual(
            self.refusal(dispositions.post_disposition, disposition_id=draft, revision=1),
            "DISPOSITION_HAS_NO_LINES",
        )


class DispositionPageTests(DispositionCase):
    def _render(self, view, request, **kwargs):
        rendered = []

        def capture(sender, template, context, **signal_kwargs):
            rendered.append(context)

        template_rendered.connect(capture)
        try:
            with test_agency_modules({INVENTORY}):
                response = view(request, **kwargs)
        finally:
            template_rendered.disconnect(capture)
        if rendered:
            response.context_data = rendered[-1]
        return response

    def call(self, view, data=None, user=None, **kwargs):
        request = RequestFactory().get("/inventory/dispositions/", data or {})
        request.cya_user = user or self.admin
        return self._render(view, request, **kwargs)

    def post_page(self, view, data, user=None, **kwargs):
        request = RequestFactory().post("/inventory/dispositions/", data)
        request.cya_user = user or self.admin
        return self._render(view, request, **kwargs)

    def operation_id(self, response):
        match = re.search(rb'name="operation_id" value="([^"]+)"', response.content)
        self.assertIsNotNone(match, "the form carries no operation_id")
        return match.group(1).decode()

    def test_list_new_detail_and_reason_pages_render(self):
        self.stock(2)
        response = self.call(disposition_list)
        self.assertContains(response, "Dispositions")
        response = self.call(disposition_new)
        self.assertContains(response, "New disposition")
        response = self.call(disposition_reason_list)
        self.assertContains(response, "Disposition reasons")
        draft = self.ddraft([self.dline(1, self.suggested(1))])
        response = self.call(disposition_detail, disposition_id=draft)
        self.assertContains(response, "Damaged")
        self.assertContains(response, "History")

    def test_a_saved_ambiguous_item_stays_visible_in_its_draft(self):
        group = self.stock(2)
        duplicate = self.create_item(internal_id="GLV-2")
        draft = self.ddraft([self.dline(1, [self.pick(group, 1)])])

        page = self.call(disposition_detail, disposition_id=draft)

        self.assertContains(page, "current draft item with an ambiguous label")
        self.assertContains(page, f'name="line-0-item" value="{self.item_id}"')
        self.assertNotContains(page, f'name="line-0-item" value="{duplicate}"')

    def test_history_hides_lines_at_locations_the_viewer_cannot_see(self):
        shelf_item = self.item_id
        self.stock(2)
        shelf_group = self.group()
        cabinet_item = self.create_item(internal_id="CABINET-DISP")
        self.post("RECEIPT", [self.line(self.cabinet, 2, item_id=cabinet_item)])
        cabinet_group = StockBalance.objects.get(item_id=cabinet_item, location_id=self.cabinet)
        draft = self.ddraft([self.dline(1, [self.pick(shelf_group, 1)])], notes="hidden old notes")
        self.update(
            draft,
            [
                self.dline(
                    1,
                    [self.pick(cabinet_group, 1)],
                    item_id=cabinet_item,
                    location_id=self.cabinet,
                )
            ],
            notes="visible new notes",
        )
        self.allow("view_stock", self.cabinet)
        self.allow("adjust", self.cabinet)
        response = self.call(disposition_detail, user=self.supervisor, disposition_id=draft)
        self.assertEqual(response.status_code, 200)
        history = response.context_data["history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["sequence"], 1)
        self.assertEqual(history[0]["notes"], "visible new notes")
        self.assertTrue(
            all(
                line["location_id"] != str(self.shelf)
                for event in history
                for line in event["lines"]
            )
        )
        body = response.content.decode()
        self.assertNotIn(str(self.shelf), body)
        self.assertNotIn(str(shelf_item), body)
        self.assertNotIn(str(shelf_group.pk), body)
        self.assertNotIn("hidden old notes", body)
        self.assertIn(str(cabinet_item), body)

    def test_candidate_groups_are_absent_without_view_stock_at_the_line_location(self):
        quarantine = self.location("Synthetic candidate quarantine", kind="QUARANTINE")
        self.post(
            "RECEIPT",
            [
                self.line(quarantine, 731, lot="LEAK-LOT", expiry="2030-01-31"),
                self.line(self.shelf, 7, lot="PUBLIC-LOT", expiry="2031-02-03"),
            ],
        )
        hidden = self.group(location_id=quarantine, lot="LEAK-LOT", expiry="2030-01-31")
        shown = self.group(location_id=self.shelf, lot="PUBLIC-LOT", expiry="2031-02-03")
        self.allow("adjust", quarantine)
        self.allow("adjust", self.shelf)
        self.allow("view_stock", self.shelf)
        values = {
            "action": "save",
            "reason_id": str(self.reasons["DAMAGED"].pk),
            "supplier_id": "",
            "notes": "",
            "line_count": "2",
            "line-0-item": self.item_id,
            "line-0-variant": "",
            "line-0-unit": "",
            "line-0-quantity": "1",
            "line-0-location": quarantine,
            "line-0-picks": "",
            "line-1-item": self.item_id,
            "line-1-variant": "",
            "line-1-unit": "",
            "line-1-quantity": "1",
            "line-1-location": self.shelf,
            "line-1-picks": "",
        }
        draft = self.ddraft([])
        new_form = self.call(disposition_new, user=self.supervisor)
        detail_form = self.call(disposition_detail, user=self.supervisor, disposition_id=draft)
        new_values = values | {"operation_id": self.operation_id(new_form)}
        detail_values = values | {
            "operation_id": self.operation_id(detail_form),
            "revision": "1",
        }
        with mock.patch(
            "cya.inventory.disposition_views.allocation.suggest",
            side_effect=CommandRefused("LOCATION_NOT_FOUND"),
        ):
            responses = (
                self.post_page(disposition_new, new_values, user=self.supervisor),
                self.post_page(
                    disposition_detail,
                    detail_values,
                    user=self.supervisor,
                    disposition_id=draft,
                ),
            )
        for response in responses:
            with self.subTest(status=response.status_code):
                self.assertEqual(response.status_code, 400)
                rows = response.context_data["rows"]
                self.assertEqual(rows[0]["candidates"], [])
                self.assertEqual(
                    [candidate["balance_id"] for candidate in rows[1]["candidates"]],
                    [str(shown.pk)],
                )
                body = response.content.decode()
                self.assertNotIn(str(hidden.pk), body)
                self.assertNotIn("LEAK-LOT", body)
                self.assertNotIn("2030-01-31", body)
                self.assertNotIn("731 each", body)
                self.assertNotIn("In quarantine", body)
                self.assertIn(str(shown.pk), body)
                self.assertIn("PUBLIC-LOT", body)

    def test_forms_carry_operation_ids_and_normal_saves_succeed(self):
        self.stock(5)
        form = self.call(disposition_new)
        self.assertContains(form, 'name="operation_id"')
        values = {
            "action": "save",
            "operation_id": self.operation_id(form),
            "reason_id": str(self.reasons["DAMAGED"].pk),
            "supplier_id": "",
            "notes": "",
            "line_count": "1",
            "line-0-item": self.item_id,
            "line-0-variant": "",
            "line-0-unit": "",
            "line-0-quantity": "1",
            "line-0-location": self.shelf,
            "line-0-picks": "",
        }
        response = self.post_page(disposition_new, values)
        self.assertEqual(response.status_code, 302)
        draft = InventoryDisposition.objects.get()
        self.assertEqual(
            response.headers["Location"], f"/inventory/dispositions/{draft.pk}/?saved=1"
        )
        detail = self.call(disposition_detail, disposition_id=draft.pk)
        self.assertContains(detail, 'name="operation_id"')
        self.assertContains(detail, "Damaged")

        reasons = self.call(disposition_reason_list)
        self.assertContains(reasons, 'name="operation_id"')
        response = self.post_page(
            disposition_reason_list,
            {
                "action": "add",
                "operation_id": self.operation_id(reasons),
                "name": "Synthetic training",
                "sort_order": "50",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            InventoryDispositionReason.objects.filter(
                organization=self.org, name="Synthetic training"
            ).exists()
        )

    def test_a_denied_suggestion_is_a_forbidden_response_not_a_server_error(self):
        self.stock(1)
        self.allow("adjust", self.shelf)
        self.allow("view_stock", self.cabinet)
        form = self.call(disposition_new, user=self.supervisor)
        detail = self.ddraft([])
        detail_form = self.call(disposition_detail, user=self.supervisor, disposition_id=detail)
        values = {
            "action": "save",
            "reason_id": str(self.reasons["DAMAGED"].pk),
            "supplier_id": "",
            "notes": "",
            "line_count": "1",
            "line-0-item": self.item_id,
            "line-0-variant": "",
            "line-0-unit": "",
            "line-0-quantity": "1",
            "line-0-location": self.cabinet,
            "line-0-picks": "",
        }
        responses = (
            self.post_page(
                disposition_new,
                values | {"operation_id": self.operation_id(form)},
                user=self.supervisor,
            ),
            self.post_page(
                disposition_detail,
                values
                | {
                    "operation_id": self.operation_id(detail_form),
                    "revision": "1",
                },
                user=self.supervisor,
                disposition_id=detail,
            ),
        )
        for response in responses:
            with self.subTest(status=response.status_code):
                self.assertEqual(response.status_code, 403)
        self.assertFalse(InventoryDisposition.objects.exclude(pk=detail).exists())

    def test_a_partly_filled_row_is_not_silently_dropped(self):
        self.stock(5)
        form = self.call(disposition_new)
        response = self.post_page(
            disposition_new,
            {
                "action": "save",
                "operation_id": self.operation_id(form),
                "reason_id": str(self.reasons["DAMAGED"].pk),
                "supplier_id": "",
                "notes": "",
                "line_count": "2",
                "line-0-item": self.item_id,
                "line-0-variant": "",
                "line-0-unit": "",
                "line-0-quantity": "1",
                "line-0-location": self.shelf,
                "line-0-picks": "",
                "line-1-item": "",
                "line-1-variant": "",
                "line-1-unit": "",
                "line-1-quantity": "1",
                "line-1-location": self.shelf,
                "line-1-picks": "",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(InventoryDisposition.objects.exists())

    def test_a_malformed_row_is_preserved_for_correction(self):
        self.stock(5)
        form = self.call(disposition_new)
        response = self.post_page(
            disposition_new,
            {
                "action": "save",
                "operation_id": self.operation_id(form),
                "reason_id": str(self.reasons["DAMAGED"].pk),
                "supplier_id": "",
                "notes": "",
                "line_count": "1",
                "line-0-item": self.item_id,
                "line-0-variant": "",
                "line-0-unit": "",
                "line-0-quantity": "",
                "line-0-location": self.shelf,
                "line-0-picks": "",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.context_data["rows"][0]["item_id"], self.item_id)
        self.assertEqual(response.context_data["rows"][0]["quantity"], "")
        self.assertFalse(InventoryDisposition.objects.exists())

    def test_an_inactive_current_reason_is_still_a_choice_on_the_edit_form(self):
        reason_id = self.add_reason("Temporary reason")
        self.stock(1)
        with test_agency_modules({INVENTORY}):
            draft = self.invoke(
                dispositions.create_disposition,
                header={"reason_id": reason_id, "supplier_id": None, "notes": ""},
                lines=[self.dline(1, self.suggested(1))],
            ).body["disposition_id"]
            self.invoke(
                disposition_reasons.set_disposition_reason_active,
                reason_id=reason_id,
                revision=InventoryDispositionReason.objects.get(pk=reason_id).revision,
                active=False,
            )
        response = self.call(disposition_detail, disposition_id=draft)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Temporary reason (inactive)")
        self.assertContains(response, f'value="{reason_id}"')

    def test_a_posted_line_shows_its_packaging_unit(self):
        box = self.add_unit(self.item_id, "box", 10)
        self.stock(10)
        draft = self.ddraft([self.dline(1, self.suggested(10), unit_conversion_id=box)])
        self.submit(draft)
        response = self.call(disposition_detail, disposition_id=draft)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1 box from")

    def test_an_unknown_reason_action_changes_nothing(self):
        reason_id = self.add_reason("Keep this name")
        form = self.call(disposition_reason_list)
        response = self.post_page(
            disposition_reason_list,
            {
                "action": "delete",
                "operation_id": self.operation_id(form),
                "reason_id": reason_id,
                "revision": "1",
                "name": "Changed by a bad action",
                "sort_order": "1",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            InventoryDispositionReason.objects.get(pk=reason_id).name, "Keep this name"
        )
