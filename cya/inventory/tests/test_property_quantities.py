"""Assignment of returnable quantities (SPEC 10.13 PROP-5, PROP-6, 10.7 CST-2, CST-3, CST-5,
IAZ-2, IAZ-5; issue #613 part B), and what a recipient has."""

import datetime
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.inventory import allocation, catalog, costs, ledger, recipients
from cya.inventory import assignment as assignments
from cya.inventory import property as assets
from cya.inventory.assignment_views import assignment_detail, my_property, recipient_property
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    CostLayer,
    LedgerLine,
    LedgerTransaction,
    PropertyAssignment,
    PropertyAssignmentEvent,
    StockBalance,
)
from cya.inventory.property_views import property_list
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_costs import CostCase
from cya.inventory.tests.test_ledger import LATER
from cya.inventory.tests.test_property import ASSET, MONITOR
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.installed import requires_module

RADIO = {
    **GLOVES,
    "internal_id": "RAD-1",
    "name": "Synthetic radio battery",
    "tracking_mode": "RETURNABLE",
}


class QuantityCase(CostCase):
    def setUp(self):
        super().setUp()
        # AC-49(6): two receipts of one returnable item, 10 at 2.00 and then 12 at 3.00.
        self.item_id = self.create_item(**RADIO)
        self.person = self.invoke(
            recipients.create_recipient,
            values={"name": "Synthetic Medic", "kind": "PERSON", "external": False},
        ).body["recipient_id"]
        self.first = self.post("RECEIPT", [self.line(self.shelf, 10, unit_cost="2")])
        self.second = self.post("RECEIPT", [self.line(self.shelf, 12, unit_cost="3")])

    def assign_quantity(self, quantity, actor=None, **kwargs):
        kwargs.setdefault("item_id", self.item_id)
        kwargs.setdefault("location_id", self.shelf)
        kwargs.setdefault("assignee_kind", "RECIPIENT")
        if kwargs["assignee_kind"] == "RECIPIENT":
            kwargs.setdefault("assignee_id", self.person)
        kwargs.setdefault("kind", "INDEFINITE")
        return self.invoke(assignments.assign, actor, quantity=quantity, **kwargs).body

    def assign_refused(self, quantity, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.assign_quantity(quantity, actor, **kwargs)
        return raised.exception.reason_code

    def act(self, command, assignment_id, actor=None, **kwargs):
        kwargs.setdefault(
            "revision", PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).count()
        )
        return self.invoke(command, actor, assignment_id=assignment_id, **kwargs)

    def act_refused(self, command, assignment_id, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.act(command, assignment_id, actor, **kwargs)
        return raised.exception.reason_code

    def give_back(self, assignment_id, actor=None, **kwargs):
        return self.act(assignments.return_assignment, assignment_id, actor, **kwargs)

    def issue(self, assignment_id, actor=None, **kwargs):
        kwargs.setdefault("reason", "Synthetic issue to keep")
        return self.act(
            assignments.convert_assignment, assignment_id, actor, kind="PERMANENT", **kwargs
        )

    def latest(self, assignment_id):
        event = assignments.latest_event(PropertyAssignment.objects.get(pk=assignment_id))
        return (event.event_type, event.kind, event.outstanding_quantity, event.issued_quantity)

    def values(self, assignment_id):
        outstanding, issued = costs.assignment_value(
            PropertyAssignment.objects.get(pk=assignment_id)
        )
        return outstanding.rounded, issued.rounded

    def transactions(self, transaction_type):
        return LedgerTransaction.objects.filter(transaction_type=transaction_type)


class QuantityCommandTests(QuantityCase):
    def test_valuation_follows_stock_through_several_assignments(self):
        first = self.assign_quantity(8)["assignment_id"]
        second = self.assign_quantity(6)["assignment_id"]
        self.issue(first, quantity=3)
        # The 5 still outstanding, and 1 of the 3 issued: PROP-6 accepts its voluntary return.
        self.give_back(first, quantity=6, location_id=self.cabinet)
        self.give_back(second, quantity=2, location_id=self.shelf)
        total = costs.valuation(self.admin)
        self.assertEqual(len(total.groups), 2)
        for balance, value in total.groups:
            alone = costs.group_value(StockBalance.objects.get(pk=balance.pk))
            self.assertEqual(
                (value.known, value.known_quantity, value.unknown_quantity),
                (alone.known, alone.known_quantity, alone.unknown_quantity),
            )
        self.assertEqual((total.known_quantity, total.unknown_quantity), (16, 0))

    def test_an_assignment_takes_the_first_layers_and_posts_them_out_to_it(self):
        body = self.assign_quantity(15)
        assignment_id = body["assignment_id"]
        row = PropertyAssignment.objects.get(pk=assignment_id)
        self.assertEqual((row.asset_id, str(row.item_id), row.quantity), (None, self.item_id, 15))
        self.assertEqual(str(row.home_location_id), self.shelf)
        self.assertEqual(self.balance(self.shelf), 7)
        posted = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(posted.transaction_type, "PROPERTY_ASSIGN")
        lines = LedgerLine.objects.filter(ledger_transaction=posted)
        self.assertEqual({str(line.property_assignment_id) for line in lines}, {assignment_id})
        self.assertEqual(sum(line.base_quantity for line in lines), -15)
        self.assertEqual(self.latest(assignment_id), ("ASSIGNED", "INDEFINITE", 15, 0))
        # CST-2: 10 at 2.00 and 5 of the 12 at 3.00 stay accountable to the assignment.
        self.assertEqual(self.values(assignment_id), (Decimal("35.00"), Decimal("0.00")))
        self.assertEqual(self.value(self.shelf).rounded, Decimal("21.00"))
        audit = AuditEvent.objects.get(action="PROPERTY_ASSIGNMENT_ASSIGN", target_id=assignment_id)
        self.assertEqual((audit.target_type, audit.outcome), ("PROPERTY_ASSIGNMENT", "SUCCEEDED"))

    def test_a_partial_return_elsewhere_brings_back_the_same_layers_at_their_cost(self):
        assignment_id = self.assign_quantity(15)["assignment_id"]
        body = self.give_back(assignment_id, quantity=6, location_id=self.cabinet).body
        returned = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(returned.transaction_type, "PROPERTY_RETURN")
        self.assertEqual(self.balance(self.cabinet), 6)
        self.assertEqual(self.latest(assignment_id), ("RETURNED", "INDEFINITE", 9, 0))
        # The first 6 taken (at 2.00) came back, as a transfer's incoming side: no new layer.
        self.assertEqual(self.value(self.cabinet).rounded, Decimal("12.00"))
        self.assertEqual(
            [(str(origin), quantity, moved) for origin, quantity, moved in self.held(self.cabinet)],
            [(self.first, 6, True)],
        )
        self.assertFalse(CostLayer.objects.filter(ledger_line__ledger_transaction=returned))
        self.assertEqual(self.values(assignment_id), (Decimal("23.00"), Decimal("0.00")))
        # The rest comes back to its source and the assignment ends.
        self.give_back(assignment_id)
        self.assertEqual(self.balance(self.shelf), 16)
        self.assertEqual(self.value(self.shelf).rounded, Decimal("44.00"))
        self.assertEqual(self.latest(assignment_id), ("RETURNED", "INDEFINITE", 0, 0))
        self.assertEqual(self.values(assignment_id), (Decimal("0.00"), Decimal("0.00")))
        self.assertEqual(
            self.act_refused(assignments.return_assignment, assignment_id), "ASSIGNMENT_RETURNED"
        )
        self.assertFalse(assignments.still_open(PropertyAssignment.objects.all()).exists())

    def test_an_inactive_item_is_not_assigned_but_what_was_assigned_still_comes_back(self):
        """CAT-1: an inactive item cannot be issued, so no quantity of it is assigned (issue #613
        review); a quantity assigned before it was deactivated still comes back (PROP-4)."""
        assignment_id = self.assign_quantity(3)["assignment_id"]
        revision = CatalogItem.objects.get(pk=self.item_id).revision
        self.invoke(catalog.set_item_active, item_id=self.item_id, revision=revision, active=False)
        self.assertEqual(self.assign_refused(2), "CATALOG_ITEM_INACTIVE")
        self.assertEqual(self.transactions("PROPERTY_ASSIGN").count(), 1)
        self.give_back(assignment_id)
        self.assertEqual(self.balance(self.shelf), 22)
        self.assertEqual(self.latest(assignment_id), ("RETURNED", "INDEFINITE", 0, 0))

    def test_an_inactive_variant_is_not_assigned(self):
        radios = self.create_item(**{**RADIO, "internal_id": "RAD-V", "name": "Synthetic radio V"})
        small = self.invoke(
            catalog.create_variant,
            item_id=radios,
            values={"internal_id": "RAD-V-S", "attributes": {"Size": "S"}},
        ).body["variant_id"]
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 4, item_id=radios, variant_id=small, unit_cost="2")],
        )
        revision = CatalogVariant.objects.get(pk=small).revision
        self.invoke(
            catalog.set_variant_active,
            item_id=radios,
            variant_id=small,
            revision=revision,
            active=False,
        )
        self.assertEqual(
            self.assign_refused(1, item_id=radios, variant_id=small), "CATALOG_ITEM_INACTIVE"
        )
        self.assertFalse(self.transactions("PROPERTY_ASSIGN").exists())

    def test_a_permanent_issue_leaves_outstanding_value_without_moving_stock(self):
        assignment_id = self.assign_quantity(15)["assignment_id"]
        before = (
            self.transactions("PROPERTY_RETURN").count()
            + self.transactions("PROPERTY_ASSIGN").count()
        )
        self.issue(assignment_id, quantity=5)
        self.assertEqual(
            self.transactions("PROPERTY_RETURN").count()
            + self.transactions("PROPERTY_ASSIGN").count(),
            before,
        )
        self.assertEqual(self.balance(self.shelf), 7)
        # The rest stays outstanding on its terms (CST-5).
        self.assertEqual(self.latest(assignment_id), ("CONVERTED", "INDEFINITE", 10, 5))
        self.assertEqual(self.values(assignment_id), (Decimal("25.00"), Decimal("10.00")))
        # A voluntary return after a permanent issue is accepted: outstanding stock first.
        self.give_back(assignment_id, quantity=12)
        self.assertEqual(self.latest(assignment_id), ("RETURNED", "INDEFINITE", 0, 3))
        self.assertEqual(self.balance(self.shelf), 19)
        self.assertEqual(self.values(assignment_id), (Decimal("0.00"), Decimal("6.00")))
        # Converting issued stock back makes it outstanding again.
        self.act(
            assignments.convert_assignment,
            assignment_id,
            kind="INDEFINITE",
            reason="Synthetic issue undone",
            quantity=2,
        )
        self.assertEqual(self.latest(assignment_id), ("CONVERTED", "INDEFINITE", 2, 1))
        self.assertEqual(self.values(assignment_id), (Decimal("4.00"), Decimal("2.00")))

    def test_issuing_all_that_is_outstanding_makes_the_assignment_permanent(self):
        assignment_id = self.assign_quantity(15)["assignment_id"]
        self.issue(assignment_id)
        self.assertEqual(self.latest(assignment_id), ("CONVERTED", "PERMANENT", 0, 15))
        self.assertEqual(self.values(assignment_id), (Decimal("0.00"), Decimal("35.00")))
        self.assertEqual(self.act_refused(self.issue_command, assignment_id), "NOTHING_OUTSTANDING")
        self.assertEqual(
            self.act_refused(
                assignments.override_policy,
                assignment_id,
                kind="INDEFINITE",
                reason="Synthetic",
            ),
            "ASSIGNMENT_PERMANENT",
        )
        # A permanent issue of the whole quantity at assignment is also accepted.
        whole = self.assign_quantity(3, kind="PERMANENT")["assignment_id"]
        self.assertEqual(self.latest(whole), ("ASSIGNED", "PERMANENT", 0, 3))

    def issue_command(self, **kwargs):
        return assignments.convert_assignment(
            kind="PERMANENT", reason="Synthetic issue to keep", **kwargs
        )

    def test_each_refusal_changes_nothing(self):
        consumable = self.create_item(**{**GLOVES, "internal_id": "GLV-9"})
        self.assertEqual(self.assign_refused(1, item_id=consumable), "ITEM_NOT_RETURNABLE")
        for bad in (0, -1, "3", True, allocation.MAX_QUANTITY + 1):
            with self.subTest(quantity=bad):
                self.assertEqual(self.assign_refused(bad), "INVALID_QUANTITY")
        self.assertEqual(self.assign_refused(23), "INSUFFICIENT_STOCK")
        self.assertEqual(self.assign_refused(1, revision=1), "INVALID_REVISION")
        self.assertEqual(self.assign_refused(1, location_id=str(uuid4())), "LOCATION_NOT_FOUND")
        self.assertEqual(self.assign_refused(1, item_id=str(uuid4())), "CATALOG_ITEM_NOT_FOUND")
        self.assertEqual(
            self.assign_refused(
                1, assignee_kind="LOCATION", assignee_id=self.cabinet, kind="PERMANENT"
            ),
            "PERMANENT_NEEDS_RECIPIENT",
        )
        self.assertFalse(PropertyAssignment.objects.exists())
        self.assertEqual(self.balance(self.shelf), 22)

        assignment_id = self.assign_quantity(15)["assignment_id"]
        self.assertEqual(
            self.act_refused(assignments.return_assignment, assignment_id, quantity=16),
            "RETURN_EXCEEDS_OUTSTANDING",
        )
        self.assertEqual(
            self.act_refused(assignments.return_assignment, assignment_id, quantity=0),
            "INVALID_QUANTITY",
        )
        self.assertEqual(
            self.act_refused(self.issue_command, assignment_id, quantity=16),
            "CONVERSION_EXCEEDS_QUANTITY",
        )
        self.assertEqual(
            self.act_refused(
                assignments.convert_assignment, assignment_id, kind="INDEFINITE", reason="x"
            ),
            "NOT_A_CONVERSION",
        )
        self.assertEqual(self.latest(assignment_id), ("ASSIGNED", "INDEFINITE", 15, 0))
        self.assertEqual(self.balance(self.shelf), 7)

        # A location assignee's quantity cannot be permanently issued.
        placed = self.assign_quantity(1, assignee_kind="LOCATION", assignee_id=self.cabinet)[
            "assignment_id"
        ]
        self.assertEqual(self.act_refused(self.issue_command, placed), "PERMANENT_NEEDS_RECIPIENT")

    def test_stock_that_is_there_but_unusable_is_named_so(self):
        # LOT-4: the source holds enough, but not enough of it is usable.
        with self.assertRaises(CommandRefused) as raised:
            assignments._shortfall(str(self.org.pk), self.item_id, None, self.shelf, 22)
        self.assertEqual(raised.exception.reason_code, "STOCK_NOT_USABLE")
        with self.assertRaises(CommandRefused) as raised:
            assignments._shortfall(str(self.org.pk), self.item_id, None, self.shelf, 23)
        self.assertEqual(raised.exception.reason_code, "INSUFFICIENT_STOCK")

    def test_too_many_stock_groups_is_refused(self):
        self.post("RECEIPT", [self.line(self.shelf, 1, lot="L2", unit_cost="1")])
        with mock.patch.object(ledger, "MAX_LINES", 1):
            self.assertEqual(self.assign_refused(23), "TOO_MANY_STOCK_GROUPS")
        self.assertFalse(PropertyAssignment.objects.exists())

    def test_the_generic_posting_never_posts_property_types(self):
        for transaction_type in ("PROPERTY_ASSIGN", "PROPERTY_RETURN"):
            with self.subTest(transaction_type=transaction_type):
                self.assertEqual(
                    self.refused(transaction_type, [self.line(self.shelf, 1)]),
                    "PROPERTY_ASSIGNMENT_REQUIRED",
                )

    def test_denials_are_audited_and_change_nothing(self):
        # Assigning needs property at the source location (IAZ-2).
        self.allow("property", self.cabinet)
        with self.assertRaises(CommandDenied):
            self.assign_quantity(2, actor=self.supervisor)
        self.assertFalse(PropertyAssignment.objects.exists())
        self.assertEqual(self.balance(self.shelf), 22)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="PROPERTY_ASSIGNMENT_ASSIGN", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )

    def return_denied(self, assignment_id, **kwargs):
        """A return the supervisor may not make: denied, audited, and nothing written."""
        returns = self.transactions("PROPERTY_RETURN").count()
        before = (self.balance(self.shelf), self.balance(self.cabinet))
        events = PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).count()
        with self.assertRaises(CommandDenied):
            self.give_back(assignment_id, actor=self.supervisor, quantity=1, **kwargs)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="PROPERTY_ASSIGNMENT_RETURN", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertEqual(
            PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).count(), events
        )
        self.assertEqual(self.transactions("PROPERTY_RETURN").count(), returns)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), before)
        self.assertEqual(self.latest(assignment_id), ("ASSIGNED", "INDEFINITE", 4, 0))

    def test_a_return_needs_property_at_its_source(self):
        # Property where it comes back is not enough: someone else's assignment from a source
        # without property cannot be returned (IAZ-2).
        assignment_id = self.assign_quantity(4)["assignment_id"]
        self.allow("property", self.cabinet)
        self.return_denied(assignment_id, location_id=self.cabinet)
        self.return_denied(assignment_id)

    def test_a_return_needs_property_where_it_comes_back(self):
        assignment_id = self.assign_quantity(4)["assignment_id"]
        self.allow("property", self.shelf)
        self.return_denied(assignment_id, location_id=self.cabinet)
        # With property at both ends (here one location) the return is made.
        self.give_back(assignment_id, actor=self.supervisor, quantity=1)
        self.assertEqual(self.balance(self.shelf), 19)
        self.allow("property", self.cabinet)
        self.give_back(assignment_id, actor=self.supervisor, quantity=1, location_id=self.cabinet)
        self.assertEqual(self.balance(self.cabinet), 1)
        self.assertEqual(self.latest(assignment_id), ("RETURNED", "INDEFINITE", 2, 0))

    def without_view_stock(self, *locations):
        """The supervisor's role has property at ``locations`` and is denied view stock there."""
        for location_id in locations:
            self.allow("property", location_id)
            with test_agency_modules({INVENTORY}):
                set_inventory_grant(
                    built_in_role="SUPERVISOR",
                    permission="view_stock",
                    location_id=location_id,
                    effect="DENY",
                    **self.context(self.admin),
                )
            access = assets.Access(self.supervisor)
            self.assertTrue(access.allows("property", location_id))
            self.assertFalse(access.allows("view_stock", location_id))

    def test_property_without_view_stock_assigns_a_quantity(self):
        # Decision 2: taking stock for an assignment needs property at the source, not view
        # stock (allocation._prepare, require_view=False for PROPERTY_ASSIGN).
        self.without_view_stock(self.shelf)
        body = self.assign_quantity(3, actor=self.supervisor)
        row = PropertyAssignment.objects.get(pk=body["assignment_id"])
        self.assertEqual((str(row.item_id), row.quantity), (self.item_id, 3))
        posted = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(
            (posted.transaction_type, posted.actor_user_id),
            ("PROPERTY_ASSIGN", self.supervisor.pk),
        )
        lines = LedgerLine.objects.filter(ledger_transaction=posted)
        self.assertEqual({str(line.property_assignment_id) for line in lines}, {str(row.pk)})
        self.assertEqual(sum(line.base_quantity for line in lines), -3)
        self.assertEqual(self.balance(self.shelf), 19)
        self.assertEqual(self.latest(row.pk), ("ASSIGNED", "INDEFINITE", 3, 0))

    def test_property_without_view_stock_returns_a_quantity(self):
        assignment_id = self.assign_quantity(3)["assignment_id"]
        # A return needs property at both its source and where it comes back.
        self.without_view_stock(self.shelf, self.cabinet)
        body = self.give_back(
            assignment_id, actor=self.supervisor, quantity=2, location_id=self.cabinet
        ).body
        returned = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(
            (returned.transaction_type, returned.actor_user_id),
            ("PROPERTY_RETURN", self.supervisor.pk),
        )
        self.assertEqual(
            {
                str(line.property_assignment_id)
                for line in LedgerLine.objects.filter(ledger_transaction=returned)
            },
            {assignment_id},
        )
        self.assertEqual(self.balance(self.cabinet), 2)
        self.assertEqual(self.latest(assignment_id), ("RETURNED", "INDEFINITE", 1, 0))

    def test_a_replayed_assignment_posts_once(self):
        context = self.context(self.admin)
        kwargs = {
            "item_id": self.item_id,
            "quantity": 4,
            "location_id": self.shelf,
            "assignee_kind": "RECIPIENT",
            "assignee_id": self.person,
            "kind": "INDEFINITE",
        }
        with test_agency_modules({INVENTORY}):
            first = assignments.assign(**kwargs, **context)
            again = assignments.assign(**kwargs, **context)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        self.assertEqual(PropertyAssignment.objects.count(), 1)
        self.assertEqual(self.transactions("PROPERTY_ASSIGN").count(), 1)
        self.assertEqual(self.balance(self.shelf), 18)

    def test_concurrent_assignments_cannot_take_the_same_stock(self):
        self.allow("property", self.shelf)

        def assign(actor):
            try:
                return self.assign_quantity(15, actor=actor)
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(assign, (self.admin, self.supervisor)))
        refused = [result for result in results if isinstance(result, CommandRefused)]
        self.assertEqual([error.reason_code for error in refused], ["INSUFFICIENT_STOCK"])
        self.assertEqual(PropertyAssignment.objects.count(), 1)
        self.assertEqual(self.balance(self.shelf), 7)


class QuantityDatabaseTests(QuantityCase):
    def receipt(self, command_type, **response):
        with transaction.atomic():
            return append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type=command_type,
                request_digest="0" * 64,
                response_status=200,
                response_body=response,
                correlation_id=new_id(),
            )

    def raw_line(
        self, transaction_id, base_quantity, posted, *, at=None, assignment_id=None, variant=None
    ):
        if assignment_id is None and variant is None:
            return self.direct_line(transaction_id, 1, base_quantity, posted, at=at)
        # ledger_line is append-only, so the line is written once, in full: naming the assignment
        # and, with ``variant`` (an item id and a variant id), that variant's stock group at the
        # same location; otherwise the group direct_line uses.
        at = at or self.shelf
        if variant is not None:
            item_id, variant_id = variant
            balance = StockBalance.objects.get(
                item_id=item_id, variant_id=variant_id, location_id=at
            )
        else:
            item_id, variant_id = self.item_id, None
            expiry = datetime.date.fromisoformat(LATER)
            key = ledger.group_key(
                item_id=item_id, variant_id=None, location_id=at, lot="L1", expiry=expiry
            )
            balance = StockBalance.objects.filter(
                group_key=key
            ).first() or StockBalance.objects.create(
                organization=self.org,
                item_id=item_id,
                location_id=at,
                lot="L1",
                expiry=expiry,
                group_key=key,
            )
        return LedgerLine.objects.create(
            organization=self.org,
            ledger_transaction_id=transaction_id,
            line_number=1,
            balance=balance,
            item_id=item_id,
            variant_id=variant_id,
            location_id=at,
            lot=balance.lot,
            expiry=balance.expiry,
            base_quantity=base_quantity,
            quantity=abs(base_quantity),
            unit="each",
            base_per_unit=1,
            effective_at=posted.recorded_at,
            property_assignment_id=assignment_id,
        )

    def raw_posting(
        self, transaction_type, base_quantity, *, at=None, assignment_id=None, variant=None
    ):
        """A transaction written directly, bound to a receipt of the assignment command."""
        transaction_id = new_id()
        command = (
            assignments.ASSIGN if transaction_type == "PROPERTY_ASSIGN" else assignments.RETURN
        )
        response = {"transaction_id": transaction_id}
        if assignment_id is not None:
            response["assignment_id"] = str(assignment_id)
        receipt = self.receipt(command, **response)
        posted = SimpleNamespace(recorded_at=receipt.recorded_at, command=receipt)
        with transaction.atomic():
            self.raw_line(
                transaction_id,
                base_quantity,
                posted,
                at=at,
                assignment_id=assignment_id,
                variant=variant,
            )
            self.direct_transaction(transaction_id, transaction_type, 1, posted)

    def test_a_property_line_without_its_assignment_is_refused(self):
        with self.assertRaisesRegex(DatabaseError, "names its assignment"):
            self.raw_posting("PROPERTY_ASSIGN", -3)
        self.assertEqual(self.balance(self.shelf), 22)

    def test_a_line_that_does_not_fit_its_assignment_is_refused(self):
        assignment_id = self.assign_quantity(2)["assignment_id"]
        # Taken from another location than the assignment's source.
        self.post("RECEIPT", [self.line(self.cabinet, 5, unit_cost="1")])
        with self.assertRaisesRegex(DatabaseError, "fits it"):
            self.raw_posting("PROPERTY_ASSIGN", -3, at=self.cabinet, assignment_id=assignment_id)
        # Another item than the assignment's.
        other = self.create_item(**{**RADIO, "internal_id": "RAD-2"})
        radio, self.item_id = self.item_id, other
        self.post("RECEIPT", [self.line(self.shelf, 5, unit_cost="1")])
        with self.assertRaisesRegex(DatabaseError, "fits it"):
            self.raw_posting("PROPERTY_ASSIGN", -3, assignment_id=assignment_id)
        self.item_id = radio
        self.assertEqual(self.balance(self.cabinet), 5)

    def test_an_inactive_item_is_not_assigned_even_written_directly(self):
        """CAT-1 in the database (issue #613 review): a PROPERTY_ASSIGN transaction of an inactive
        item is refused when it seals its lines, even with the assignment command's receipt."""
        assignment_id = self.assign_quantity(2)["assignment_id"]
        revision = CatalogItem.objects.get(pk=self.item_id).revision
        self.invoke(catalog.set_item_active, item_id=self.item_id, revision=revision, active=False)
        with self.assertRaisesRegex(DatabaseError, "active item and variant"):
            self.raw_posting("PROPERTY_ASSIGN", -3, assignment_id=assignment_id)
        self.assertEqual(self.balance(self.shelf), 20)
        self.assertEqual(self.transactions("PROPERTY_ASSIGN").count(), 1)
        # What was assigned before still comes back through the database's rules (PROP-4).
        self.give_back(assignment_id)
        self.assertEqual(self.balance(self.shelf), 22)

    def test_an_inactive_variant_is_not_assigned_even_written_directly(self):
        """CAT-1 in the database for a variant (issue #613 review): the item stays active, its
        variant is deactivated, and a directly written PROPERTY_ASSIGN of it is refused."""
        radios = self.create_item(
            **{**RADIO, "internal_id": "RAD-DB", "name": "Synthetic radio DB"}
        )
        small = self.invoke(
            catalog.create_variant,
            item_id=radios,
            values={"internal_id": "RAD-DB-S", "attributes": {"Size": "S"}},
        ).body["variant_id"]
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 6, item_id=radios, variant_id=small, unit_cost="2")],
        )
        assignment_id = self.assign_quantity(2, item_id=radios, variant_id=small)["assignment_id"]
        revision = CatalogVariant.objects.get(pk=small).revision
        self.invoke(
            catalog.set_variant_active,
            item_id=radios,
            variant_id=small,
            revision=revision,
            active=False,
        )
        self.assertTrue(CatalogItem.objects.get(pk=radios).active)
        with self.assertRaisesRegex(DatabaseError, "active item and variant"):
            self.raw_posting(
                "PROPERTY_ASSIGN", -3, assignment_id=assignment_id, variant=(radios, small)
            )
        self.assertEqual(self.balance(self.shelf, item_id=radios, variant_id=small), 4)
        self.assertEqual(self.transactions("PROPERTY_ASSIGN").count(), 1)
        # What was assigned before still comes back through the database's rules (PROP-4).
        self.give_back(assignment_id)
        self.assertEqual(self.balance(self.shelf, item_id=radios, variant_id=small), 6)

    def test_an_event_must_match_its_quantities(self):
        assignment_id = self.assign_quantity(15)["assignment_id"]
        assignment = PropertyAssignment.objects.get(pk=assignment_id)
        receipt = self.receipt(assignments.CONVERT, assignment_id=assignment_id)
        with self.assertRaisesRegex(DatabaseError, "quantities do not follow"):
            with transaction.atomic():
                assignments._event(
                    receipt,
                    SimpleNamespace(user=self.admin, roles=["ADMINISTRATOR"]),
                    assignment,
                    "CONVERTED",
                    kind="INDEFINITE",
                    expected=None,
                    overridden=False,
                    prior=None,
                    reason="Synthetic",
                    quantity=5,
                    outstanding=15,
                    issued=5,
                )
        self.assertEqual(self.latest(assignment_id), ("ASSIGNED", "INDEFINITE", 15, 0))


class QuantityPageTests(QuantityCase):
    def call(self, view, user, path, method="get", data=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_the_property_page_assigns_a_quantity(self):
        page = self.call(property_list, self.admin, "/inventory/property/")
        self.assertContains(page, 'value="assign_quantity"')
        self.assertContains(page, RADIO["name"])
        response = self.call(
            property_list,
            self.admin,
            "/inventory/property/",
            method="post",
            data={
                "action": "assign_quantity",
                "item": self.item_id,
                "quantity": "4",
                "source_location_id": self.shelf,
                "assignee_kind": "RECIPIENT",
                "recipient_id": self.person,
                "kind": "INDEFINITE",
            },
        )
        self.assertEqual(response.status_code, 302)
        row = PropertyAssignment.objects.get()
        self.assertEqual(response["Location"], f"/inventory/assignments/{row.pk}/?saved=1")
        self.assertEqual(self.balance(self.shelf), 18)

    @requires_module("vehicle_checks")
    def test_property_page_keeps_vehicle_names_on_quantity_assignments(self):
        vehicle = self.vehicles[0]
        with test_agency_modules({INVENTORY, VEHICLE_CHECKS}, agency_id=self.org.pk):
            self.assign_quantity(1, assignee_kind="VEHICLE", assignee_id=str(vehicle.pk))
        page = self.call(property_list, self.admin, "/inventory/property/")
        self.assertContains(page, vehicle.display_name)

    def test_cost_is_shown_only_with_financial_view_at_the_source(self):
        assignment_id = self.assign_quantity(15)["assignment_id"]
        self.allow("property", self.shelf)
        path = f"/inventory/assignments/{assignment_id}/"
        full = self.call(assignment_detail, self.admin, path, assignment_id=assignment_id)
        self.assertContains(full, "Outstanding value")
        self.assertContains(full, "35.00")
        bare = self.call(assignment_detail, self.supervisor, path, assignment_id=assignment_id)
        self.assertContains(bare, "Outstanding")
        self.assertNotContains(bare, "Outstanding value")
        self.assertNotContains(bare, "35.00")
        listing = self.call(property_list, self.supervisor, "/inventory/property/")
        self.assertContains(listing, RADIO["name"])
        self.assertNotContains(listing, "35.00")

    def test_the_assignment_page_returns_part_of_a_quantity(self):
        assignment_id = self.assign_quantity(15)["assignment_id"]
        path = f"/inventory/assignments/{assignment_id}/"
        response = self.call(
            assignment_detail,
            self.admin,
            path,
            method="post",
            data={
                "action": "return",
                "assignment_revision": "1",
                "quantity": "5",
                "return_location_id": self.cabinet,
            },
            assignment_id=assignment_id,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.balance(self.cabinet), 5)
        self.assertEqual(self.latest(assignment_id), ("RETURNED", "INDEFINITE", 10, 0))

    def test_my_property_lists_quantities(self):
        mine = self.invoke(
            recipients.create_recipient,
            values={"name": "Synthetic Crew Member", "kind": "PERSON", "external": False},
            user_id=str(self.crew.pk),
        ).body["recipient_id"]
        self.assign_quantity(3, assignee_id=mine)
        page = self.call(my_property, self.crew, "/inventory/my-property/")
        self.assertContains(page, RADIO["name"])
        # No grant is read for My property, so no value is shown (CST-3).
        self.assertNotContains(page, "6.00")


class RecipientPropertyPageTests(QuantityCase):
    call = QuantityPageTests.call

    def setUp(self):
        super().setUp()
        monitor = self.create_item(**MONITOR)
        self.asset_id = self.invoke(
            assets.create_asset,
            item_id=monitor,
            home_location_id=self.cabinet,
            values=ASSET,
            acquisition_cost="1250.50",
        ).body["asset_id"]
        self.invoke(
            assignments.assign,
            asset_id=self.asset_id,
            revision=1,
            assignee_kind="RECIPIENT",
            assignee_id=self.person,
            kind="INDEFINITE",
        )
        self.assign_quantity(15)
        self.path = f"/inventory/recipients/{self.person}/property/"

    def page(self, user, recipient_id=None):
        return self.call(
            recipient_property, user, self.path, recipient_id=recipient_id or self.person
        )

    def test_assets_and_quantities_are_listed_together_with_their_value(self):
        page = self.page(self.admin)
        self.assertContains(page, ASSET["asset_tag"])
        self.assertContains(page, RADIO["name"])
        self.assertContains(page, "1250.50")
        self.assertContains(page, "35.00")
        self.assertContains(page, "1285.50")
        for row in PropertyAssignment.objects.all():
            self.assertContains(page, f"/inventory/assignments/{row.pk}/")

    def test_only_assignments_at_the_viewers_property_locations_are_listed(self):
        self.allow("property", self.shelf)
        page = self.page(self.supervisor)
        self.assertContains(page, RADIO["name"])
        self.assertNotContains(page, ASSET["asset_tag"])
        # Property without financial view shows no value (CST-3).
        self.assertNotContains(page, "35.00")
        self.assertContains(page, "Not shown")

    def test_a_viewer_with_property_nowhere_gets_not_found(self):
        with self.assertRaises(Http404):
            self.page(self.crew)
        with self.assertRaises(Http404):
            self.page(self.admin, recipient_id=str(uuid4()))
        with self.assertRaises(Http404):
            self.page(self.admin, recipient_id="not-an-id")

    def test_a_viewer_who_may_see_none_of_the_recipients_assignments_gets_not_found(self):
        """Property elsewhere does not reveal a recipient's name (IAZ-5, issue #613 review)."""
        self.allow("property", self.shelf)
        self.assertContains(self.page(self.supervisor), RADIO["name"])
        quantity = PropertyAssignment.objects.get(asset__isnull=True)
        self.give_back(str(quantity.pk))
        # Only the asset, homed at the cabinet, is still open: the supervisor sees none of it.
        with self.assertRaises(Http404):
            self.page(self.supervisor)
        # A recipient with nothing open reads the same, even to an Administrator.
        self.give_back(str(PropertyAssignment.objects.get(asset__isnull=False).pk))
        with self.assertRaises(Http404):
            self.page(self.admin)

    def test_a_returned_quantity_is_no_longer_listed(self):
        quantity = PropertyAssignment.objects.get(asset__isnull=True)
        self.give_back(str(quantity.pk))
        page = self.page(self.admin)
        self.assertNotContains(page, RADIO["name"])
        self.assertContains(page, ASSET["asset_tag"])
