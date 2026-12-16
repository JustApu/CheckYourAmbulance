"""Posting finance-entered receipt costs without financial manage (SPEC 10.8 MOV-1, 10.7 CST-3,
AC-49 item 7; issue #667, cost option B)."""

import copy
import datetime
import importlib
import json
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory

from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import ledger, receiving
from cya.inventory.models import (
    CostLayer,
    InventoryReceiptEvent,
    InventoryReceiptLine,
    LedgerTransaction,
)
from cya.inventory.receiving_views import receipt_detail
from cya.inventory.tests.test_ledger import LATER
from cya.inventory.tests.test_receiving import ReceivingCase
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.pages import page_text

COST_CHANGES = {
    "quantity": {"quantity": 6},
    "lot": {"lot": "L9"},
    "expiry": {"expiry": "2031-01-31"},
}


class CostAuthorCase(ReceivingCase):
    def setUp(self):
        super().setUp()
        # The supervisor receives stock at both locations but has no financial rights.
        self.allow("manage_stock", self.shelf)
        self.allow("manage_stock", self.cabinet)
        # A financial manager at the shelf only, who also receives there.
        self.finance = self.make_user("finance")
        self.grant(self.finance, "SUPPLY_OFFICER")
        for permission in ("manage_stock", "financial_view", "financial_manage"):
            self.allow(permission, self.shelf, role="SUPPLY_OFFICER")

    def kept(self, row, location_id, quantity, **extra):
        """A command line naming the saved line ``row``."""
        return {**self.line(location_id, quantity, **extra), "line_id": str(row.pk)}

    def priced(self, actor=None, unit_cost="3"):
        """A draft whose one shelf line has a cost entered by ``actor`` (finance by default)."""
        receipt_id = self.create(
            [self.line(self.shelf, 4, unit_cost=unit_cost)], actor=actor or self.finance
        )
        return receipt_id, self.lines_of(receipt_id)[0]

    def events(self, receipt_id):
        return list(
            InventoryReceiptEvent.objects.filter(receipt_id=receipt_id).order_by("sequence")
        )

    def layer_costs(self, transaction_id):
        return [
            layer.entered_unit_cost
            for layer in CostLayer.objects.filter(
                ledger_line__ledger_transaction_id=transaction_id
            ).order_by("ledger_line__line_number")
        ]


class StockOnlyPostingTests(CostAuthorCase):
    def test_a_stock_only_user_posts_costs_finance_entered(self):
        receipt_id = self.create(
            [self.line(self.shelf, 4, unit_cost="3"), self.line(self.shelf, 2, lot="L2")],
            actor=self.finance,
        )
        costed, unknown = self.lines_of(receipt_id)
        self.assertEqual((costed.cost_author_id, costed.cost_stale), (self.finance.pk, False))
        # An unknown cost has no author.
        self.assertEqual((unknown.cost_author_id, unknown.cost_stale), (None, False))
        # A stock-only change to the header or another line keeps the cost current.
        self.update(
            receipt_id,
            [self.kept(costed, self.shelf, 4), self.kept(unknown, self.shelf, 5, lot="L2")],
            actor=self.supervisor,
            reference="PO-9",
        )
        costed = self.lines_of(receipt_id)[0]
        self.assertEqual(
            (costed.unit_cost, costed.cost_author_id, costed.cost_stale),
            (Decimal("3.0000"), self.finance.pk, False),
        )
        body = self.post_receipt(receipt_id, actor=self.supervisor)
        self.assertEqual(self.row(receipt_id).status, "POSTED")
        txn = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(txn.actor_user_id, self.supervisor.pk)
        # CST-2: the transaction carries finance's cost; posting it is not changing it.
        self.assertEqual(self.layer_costs(txn.pk), [Decimal("3.0000"), None])
        self.assertEqual(self.balance(self.shelf), 4)

    def test_the_history_and_audit_keep_the_cost_author_and_the_poster(self):
        receipt_id, _line = self.priced()
        self.post_receipt(receipt_id, actor=self.supervisor)
        created, posted = self.events(receipt_id)
        self.assertEqual(created.actor_user_id, self.finance.pk)
        self.assertEqual(posted.actor_user_id, self.supervisor.pk)
        for event in (created, posted):
            [line] = event.snapshot["lines"]
            self.assertEqual(
                (line["unit_cost"], line["cost_author"], line["cost_stale"]),
                ("3.0000", str(self.finance.pk), False),
            )
        audit = AuditEvent.objects.get(
            action="INVENTORY_RECEIPT_POST", outcome="SUCCEEDED", target_id=receipt_id
        )
        # The audit names the poster (its actor) and each line's cost author, but no cost.
        self.assertEqual(audit.actor_user_id, self.supervisor.pk)
        [line] = audit.new_snapshot["values"]["lines"]
        self.assertEqual(line["cost_author"], str(self.finance.pk))
        self.assertNotIn("unit_cost", str(audit.new_snapshot))
        self.assertNotIn("cost_stale", str(audit.new_snapshot))
        self.assertNotIn("3.0000", str(audit.new_snapshot))

    def test_a_changed_cost_affecting_field_needs_the_cost_again_even_when_restored(self):
        for field, change in COST_CHANGES.items():
            with self.subTest(field=field):
                receipt_id, line = self.priced()
                self.update(
                    receipt_id,
                    [self.kept(line, self.shelf, **{"quantity": 4, **change})],
                    actor=self.supervisor,
                )
                [line] = self.lines_of(receipt_id)
                self.assertEqual(
                    (line.unit_cost, line.cost_author_id, line.cost_stale),
                    (Decimal("3.0000"), self.finance.pk, True),
                )
                # Restoring the old value keeps the cost stale.
                self.update(receipt_id, [self.kept(line, self.shelf, 4)], actor=self.supervisor)
                [line] = self.lines_of(receipt_id)
                self.assertEqual((line.quantity, line.lot, line.cost_stale), (4, "L1", True))
                with self.assertRaises(CommandDenied):
                    self.post_receipt(receipt_id, actor=self.supervisor)
                self.assertEqual(self.row(receipt_id).status, "DRAFT")
                # Finance enters the cost again, even unchanged; then it may be posted.
                self.update(
                    receipt_id,
                    [self.kept(line, self.shelf, 4, unit_cost="3")],
                    actor=self.finance,
                )
                [line] = self.lines_of(receipt_id)
                self.assertEqual((line.cost_author_id, line.cost_stale), (self.finance.pk, False))
                body = self.post_receipt(receipt_id, actor=self.supervisor)
                self.assertEqual(self.layer_costs(body["transaction_id"]), [Decimal("3.0000")])

    def test_a_financial_managers_own_field_change_also_makes_the_cost_stale(self):
        """Regression (Codex, SPEC check): only giving the cost again is re-entry."""
        receipt_id, line = self.priced()
        # Finance changes the quantity without giving the cost, then restores it.
        self.update(receipt_id, [self.kept(line, self.shelf, 6)], actor=self.finance)
        [line] = self.lines_of(receipt_id)
        self.assertEqual((line.cost_author_id, line.cost_stale), (self.finance.pk, True))
        self.update(receipt_id, [self.kept(line, self.shelf, 4)], actor=self.finance)
        [line] = self.lines_of(receipt_id)
        self.assertEqual((line.quantity, line.cost_stale), (4, True))
        with self.assertRaises(CommandDenied):
            self.post_receipt(receipt_id, actor=self.supervisor)
        denied = AuditEvent.objects.filter(
            action="INVENTORY_RECEIPT_POST", outcome="DENIED", actor_user=self.supervisor
        ).get()
        self.assertNotIn("cost", (denied.reason_code or "").lower())
        self.assertFalse(LedgerTransaction.objects.exists())
        # Finance re-enters the cost; the stock-only post now succeeds.
        self.update(receipt_id, [self.kept(line, self.shelf, 4, unit_cost="3")], actor=self.finance)
        self.post_receipt(receipt_id, actor=self.supervisor)
        self.assertEqual(self.row(receipt_id).status, "POSTED")

    def test_a_new_author_takes_over_when_another_financial_manager_changes_the_cost(self):
        receipt_id, line = self.priced()
        self.update(receipt_id, [self.kept(line, self.shelf, 4, unit_cost="3.5")])
        [line] = self.lines_of(receipt_id)
        self.assertEqual(
            (line.unit_cost, line.cost_author_id, line.cost_stale),
            (Decimal("3.5000"), self.admin.pk, False),
        )
        self.post_receipt(receipt_id, actor=self.supervisor)
        self.assertEqual(CostLayer.objects.get().entered_unit_cost, Decimal("3.5000"))

    def test_a_cost_needs_an_author_with_financial_manage_at_that_location(self):
        # Financial manage at the cabinet does not let anyone enter a shelf cost.
        self.allow("financial_manage", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.create([self.line(self.shelf, 1, unit_cost="3")], actor=self.supervisor)
        # A finance cost's author can't be erased directly (Codex 7771743339): commands replace
        # draft lines, so a line's cost author never changes in place.
        receipt_id, line = self.priced()
        with self.assertRaisesRegex(DatabaseError, "cost author is set only with its cost"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE inventory_receipt_line SET cost_author_id=NULL WHERE id=%s",
                    [str(line.pk)],
                )
        [line] = self.lines_of(receipt_id)
        self.assertEqual(line.cost_author_id, self.finance.pk)
        self.assertFalse(line.cost_stale)
        # The supervisor's financial manage at the cabinet is no help for a shelf cost.
        self.post_receipt(receipt_id, actor=self.finance)
        self.assertEqual(CostLayer.objects.get().entered_unit_cost, Decimal("3.0000"))

    def test_an_unknown_cost_given_by_finance_has_no_author(self):
        receipt_id, line = self.priced()
        self.update(
            receipt_id, [self.kept(line, self.shelf, 4, unit_cost=None)], actor=self.finance
        )
        [line] = self.lines_of(receipt_id)
        self.assertEqual(
            (line.unit_cost, line.cost_author_id, line.cost_stale), (None, None, False)
        )
        self.post_receipt(receipt_id, actor=self.supervisor)
        self.assertIsNone(CostLayer.objects.get().entered_unit_cost)

    def test_a_poster_with_financial_manage_posts_any_cost_as_before(self):
        receipt_id, line = self.priced()
        self.update(receipt_id, [self.kept(line, self.shelf, 5)], actor=self.supervisor)
        self.assertTrue(self.lines_of(receipt_id)[0].cost_stale)
        # Option A: financial manage at the line's location posts a stale cost.
        self.post_receipt(receipt_id, actor=self.finance)
        self.assertEqual(CostLayer.objects.get().entered_unit_cost, Decimal("3.0000"))

    def test_every_costed_line_must_qualify(self):
        receipt_id = self.create(
            [
                self.line(self.shelf, 4, unit_cost="3"),
                self.line(self.shelf, 2, lot="L2", unit_cost="1"),
            ],
            actor=self.finance,
        )
        first, second = self.lines_of(receipt_id)
        self.update(
            receipt_id,
            [self.kept(first, self.shelf, 4), self.kept(second, self.shelf, 3, lot="L2")],
            actor=self.supervisor,
        )
        with self.assertRaises(CommandDenied):
            self.post_receipt(receipt_id, actor=self.supervisor)
        self.assertEqual(self.row(receipt_id).status, "DRAFT")

    def test_the_ledger_accepts_authored_costs_only_for_receipts(self):
        actor = mock.Mock(user=self.supervisor)
        lines = [self.line(self.shelf, 1, unit_cost="3")]
        for transaction_type, authored in (
            ("OPENING_BALANCE", {0}),
            ("RECEIPT", {1}),
            ("RECEIPT", {True}),
        ):
            with self.subTest(transaction_type=transaction_type, authored=authored):
                with self.assertRaises(ValueError):
                    ledger.prepare_posting(
                        actor,
                        str(self.org.pk),
                        str(uuid4()),
                        transaction_type=transaction_type,
                        lines=lines,
                        authored_costs=authored,
                    )
        # A direct ledger posting of a cost still needs financial manage (CST-3).
        with self.assertRaises(CommandDenied):
            self.post("RECEIPT", lines, actor=self.supervisor)


class CostAuthorDatabaseTests(CostAuthorCase):
    def test_a_direct_line_change_never_sets_an_author_or_clears_a_stale_cost(self):
        receipt_id, line = self.priced()
        with self.assertRaisesRegex(DatabaseError, "cost author is set only with its cost"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE inventory_receipt_line SET cost_author_id=%s WHERE id=%s",
                    [str(self.supervisor.pk), str(line.pk)],
                )
        # A direct change to a cost-affecting field makes the cost stale.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE inventory_receipt_line SET quantity=5 WHERE id=%s", [str(line.pk)]
            )
        [line] = self.lines_of(receipt_id)
        self.assertTrue(line.cost_stale)
        with self.assertRaisesRegex(DatabaseError, "cleared only by giving it again"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE inventory_receipt_line SET cost_stale=FALSE WHERE id=%s",
                    [str(line.pk)],
                )
        with self.assertRaises(CommandDenied):
            self.post_receipt(receipt_id, actor=self.supervisor)

    def test_an_unknown_cost_has_no_author_and_an_author_is_of_the_agency(self):
        receipt_id, line = self.priced()
        other_org = Organization.objects.create(name="Other Agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other_org, email="synthetic.stranger@example.org", display_name="X"
        )
        values = {
            "organization": self.org,
            "receipt_id": receipt_id,
            "item_id": self.item_id,
            "quantity": 1,
            "location_id": self.shelf,
            "lot": "L5",
            "expiry": datetime.date(2030, 1, 31),
        }
        for label, extra in (
            ("author without cost", {"line_number": 2, "cost_author": self.finance}),
            ("stale without cost", {"line_number": 2, "cost_stale": True}),
            (
                "author of another agency",
                {"line_number": 2, "unit_cost": Decimal("1"), "cost_author": stranger},
            ),
        ):
            with self.subTest(label), self.assertRaises(DatabaseError), transaction.atomic():
                InventoryReceiptLine.objects.create(**values, **extra)
        self.assertEqual(len(self.lines_of(receipt_id)), 1)

    def insert_event(self, receipt_id, command, actor, snapshot, sequence):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO inventory_receipt_event (id, organization_id, receipt_id, "
                "command_id, actor_user_id, actor_roles_at_time, actor_custom_roles_at_time, "
                "sequence, event_type, snapshot, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, '[]', '[]', %s, %s, %s, %s)",
                [
                    str(uuid4()),
                    str(self.org.pk),
                    receipt_id,
                    str(command.pk),
                    str(actor.pk),
                    sequence,
                    {
                        "INVENTORY_RECEIPT_CREATE": "CREATED",
                        "INVENTORY_RECEIPT_UPDATE": "UPDATED",
                    }[command.command_type],
                    json.dumps(snapshot),
                    command.recorded_at.astimezone(datetime.UTC).replace(tzinfo=None),
                ],
            )

    def test_an_event_binds_cost_authorship_and_carries_it_only_unchanged(self):
        receipt_id, line = self.priced()
        # A stock-only update whose event is withheld, so its command can be given one by hand.
        with mock.patch.object(receiving, "_write_event"):
            self.update(receipt_id, [self.kept(line, self.shelf, 6)], actor=self.supervisor)
        command = CommandReceipt.objects.get(command_type="INVENTORY_RECEIPT_UPDATE")
        [stale] = self.lines_of(receipt_id)
        self.assertTrue(stale.cost_stale)
        good = receiving.snapshot(self.row(receipt_id), [stale], costs=True)
        for label, change in (
            ("current instead of stale", lambda s: s["lines"][0].update(cost_stale=False)),
            ("another author", lambda s: s["lines"][0].update(cost_author=str(self.admin.pk))),
            ("no author", lambda s: s["lines"][0].update(cost_author=None)),
            ("no lineage", lambda s: s["lines"][0].pop("cost_stale")),
        ):
            forged = copy.deepcopy(good)
            change(forged)
            with self.subTest(label), self.assertRaisesRegex(DatabaseError, "lines do not match"):
                self.insert_event(receipt_id, command, self.supervisor, forged, 2)
        # The live line is forged current, with finance's authorship, after the quantity
        # changed: the event cannot carry finance's authorship onto the changed line.
        InventoryReceiptLine.objects.filter(pk=stale.pk).delete()
        InventoryReceiptLine.objects.create(
            id=stale.pk,
            organization=self.org,
            receipt_id=receipt_id,
            line_number=1,
            item_id=stale.item_id,
            quantity=6,
            location_id=stale.location_id,
            lot=stale.lot,
            expiry=stale.expiry,
            unit_cost=stale.unit_cost,
            cost_author=self.finance,
            cost_stale=False,
        )
        forged_live = receiving.snapshot(
            self.row(receipt_id), self.lines_of(receipt_id), costs=True
        )
        with self.assertRaisesRegex(DatabaseError, "cost author does not match its cost"):
            self.insert_event(receipt_id, command, self.supervisor, forged_live, 2)
        self.assertEqual(len(self.events(receipt_id)), 1)

    def test_a_new_receipt_names_only_its_own_actor_as_a_cost_author(self):
        with mock.patch.object(receiving, "_write_event"):
            receipt_id = self.create([self.line(self.shelf, 4)], actor=self.supervisor)
        command = CommandReceipt.objects.get(command_type="INVENTORY_RECEIPT_CREATE")
        [line] = self.lines_of(receipt_id)
        InventoryReceiptLine.objects.filter(pk=line.pk).delete()
        InventoryReceiptLine.objects.create(
            id=line.pk,
            organization=self.org,
            receipt_id=receipt_id,
            line_number=1,
            item_id=line.item_id,
            quantity=4,
            location_id=line.location_id,
            lot=line.lot,
            expiry=line.expiry,
            unit_cost=Decimal("3"),
            cost_author=self.finance,
        )
        snapshot = receiving.snapshot(self.row(receipt_id), self.lines_of(receipt_id), costs=True)
        with self.assertRaisesRegex(DatabaseError, "cost author does not match its cost"):
            self.insert_event(receipt_id, command, self.supervisor, snapshot, 1)
        self.assertEqual(len(self.events(receipt_id)), 0)


class CostAuthorReverseGuardTests(CostAuthorCase):
    """Reversing 0029/0028 must not leave cost authorship in append-only history, even when no
    current line records it (commands replace a draft's lines)."""

    def guard(self):
        from types import SimpleNamespace

        from django.apps import apps

        migration = importlib.import_module(
            "cya.inventory.migrations.0029_receipt_cost_author_rules"
        )
        migration.refuse_reverse_with_cost_authorship(apps, SimpleNamespace(connection=connection))

    def test_no_receipts_may_reverse(self):
        self.guard()

    def test_history_of_a_replaced_costed_line_blocks_the_reverse(self):
        receipt_id, _line = self.priced()
        # Replace the costed line with a new, costless one: no current line records authorship.
        self.update(receipt_id, [self.line(self.shelf, 4)], actor=self.finance)
        [line] = self.lines_of(receipt_id)
        self.assertEqual((line.cost_author_id, line.cost_stale), (None, False))
        events = list(
            InventoryReceiptEvent.objects.filter(receipt_id=receipt_id)
            .order_by("sequence")
            .values_list("snapshot", flat=True)
        )
        self.assertIn("cost_author", json.dumps(events))
        with self.assertRaisesRegex(RuntimeError, "inventory_receipt_event history records it"):
            self.guard()
        self.assertEqual(
            list(
                InventoryReceiptEvent.objects.filter(receipt_id=receipt_id)
                .order_by("sequence")
                .values_list("snapshot", flat=True)
            ),
            events,
        )


class CostAuthorPageTests(CostAuthorCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/receipts/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def form(self, rows, **header):
        data = {
            **{key: value or "" for key, value in self.header(**header).items()},
            "row_count": str(len(rows)),
        }
        for index, row in enumerate(rows):
            for field, value in row.items():
                data[f"line-{index}-{field}"] = value
        return data

    def page_row(self, line, **overrides):
        return {
            "id": str(line.pk),
            "target": self.item_id,
            "quantity": str(line.quantity),
            "location": self.shelf,
            "lot": line.lot,
            "expiry": LATER,
            **overrides,
        }

    def test_a_stock_only_poster_sees_no_cost_and_posts_from_the_page(self):
        receipt_id, _line = self.priced(unit_cost="7.25")
        page = self.call(receipt_detail, self.supervisor, receipt_id=receipt_id)
        self.assertContains(page, "Post the receipt")
        body = page_text(page)
        for hidden in ("7.25", "Entered by", "cost_shown", "cost_was", 'name="line-0-cost"'):
            self.assertNotIn(hidden, body)
        self.assertNotIn("cost", body.lower())
        posted = self.call(
            receipt_detail,
            self.supervisor,
            "post",
            {"action": "post", "revision": "1"},
            receipt_id=receipt_id,
        )
        self.assertEqual(posted.status_code, 302)
        self.assertEqual(self.row(receipt_id).status, "POSTED")
        self.assertEqual(CostLayer.objects.get().entered_unit_cost, Decimal("7.2500"))
        # The posted receipt shows the supervisor nothing about costs either.
        self.allow("view_stock", self.shelf)
        page = self.call(receipt_detail, self.supervisor, receipt_id=receipt_id)
        self.assertNotIn("cost", page.content.decode().lower())
        self.assertNotIn("Entered by", page.content.decode())

    def test_a_stale_cost_is_refused_neutrally_from_the_page(self):
        receipt_id, line = self.priced(unit_cost="7.25")
        saved = self.call(
            receipt_detail,
            self.supervisor,
            "post",
            {**self.form([self.page_row(line, quantity="5")]), "action": "save", "revision": "1"},
            receipt_id=receipt_id,
        )
        self.assertEqual(saved.status_code, 302)
        self.assertTrue(self.lines_of(receipt_id)[0].cost_stale)
        refused = self.call(
            receipt_detail,
            self.supervisor,
            "post",
            {"action": "post", "revision": "2"},
            receipt_id=receipt_id,
        )
        # The same neutral refusal as any denied post (option A).
        self.assertContains(refused, "post this receipt", status_code=403)
        self.assertNotIn("cost", refused.content.decode().lower())
        self.assertNotIn("7.25", refused.content.decode())
        self.assertEqual(self.row(receipt_id).status, "DRAFT")

    def test_an_author_without_a_display_name_is_named_by_email_never_as_legacy(self):
        # The provisioned first administrator has an empty display name; a cost it entered is
        # still attributed to it, in the editor, on the posted receipt and in the history.
        self.finance.display_name = ""
        self.finance.save(update_fields=["display_name"])
        # A posted receipt is seen with view stock at a line location (finance only drafts here).
        self.allow("view_stock", self.shelf, role="SUPPLY_OFFICER")
        receipt_id, _line = self.priced(unit_cost="7.25")
        for page in (
            self.call(receipt_detail, self.finance, receipt_id=receipt_id),
            self.post_and_show(receipt_id),
        ):
            self.assertContains(page, f"Entered by {self.finance.email}")
            self.assertNotContains(page, "Entered before cost authors were recorded")

    def post_and_show(self, receipt_id):
        self.post_receipt(receipt_id, actor=self.finance)
        return self.call(receipt_detail, self.finance, receipt_id=receipt_id)

    def test_finance_sees_the_cost_author_and_saving_the_field_enters_the_cost_again(self):
        receipt_id, line = self.priced(unit_cost="7.25")
        self.update(receipt_id, [self.kept(line, self.shelf, 5)], actor=self.supervisor)
        [line] = self.lines_of(receipt_id)
        page = self.call(receipt_detail, self.finance, receipt_id=receipt_id)
        self.assertContains(page, "Entered by User finance; the line changed since")
        self.assertContains(page, 'name="line-0-cost"')
        # Saving the page's cost field, even unchanged, is entering the cost again.
        saved = self.call(
            receipt_detail,
            self.finance,
            "post",
            {
                **self.form([self.page_row(line, cost="7.2500", cost_shown="1", cost_was="1")]),
                "action": "save",
                "revision": "2",
            },
            receipt_id=receipt_id,
        )
        self.assertEqual(saved.status_code, 302)
        [line] = self.lines_of(receipt_id)
        self.assertEqual(
            (line.unit_cost, line.cost_author_id, line.cost_stale),
            (Decimal("7.2500"), self.finance.pk, False),
        )
        history = self.call(receipt_detail, self.finance, receipt_id=receipt_id)
        self.assertContains(history, "Entered by User finance")
        self.post_receipt(receipt_id, actor=self.supervisor)
        self.assertEqual(self.row(receipt_id).status, "POSTED")
