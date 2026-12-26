"""Withdrawals and custom destinations (SPEC 10.8 MOV-2 to MOV-6, LED-5, DSC-1; issue #590)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import catalog, withdrawals
from cya.inventory.commands import retire_location
from cya.inventory.models import (
    CatalogItem,
    InventoryDestination,
    InventoryDestinationEvent,
    InventoryDiscrepancy,
    InventoryDiscrepancyEvent,
    InventoryWithdrawal,
    InventoryWithdrawalEvent,
    InventoryWithdrawalLine,
    InventoryWithdrawalPick,
    LedgerLine,
    LedgerTransaction,
    StorageLocation,
)
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.withdrawal_views import (
    destination_list,
    withdrawal_detail,
    withdrawal_list,
    withdrawal_new,
)
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.documents import create_command_in_flight
from cya.testing.installed import requires_module

TRAINING = {"destination": "TRAINING"}
# A draft header written directly, as only its running create command may (issue #684).
INSERT_WITHDRAWAL = (
    "INSERT INTO inventory_withdrawal (id, organization_id, status, destination,"
    " destination_text, notes, revision, created_by_id, created_at)"
    " VALUES (%s, %s, 'DRAFT', %s, %s, '', 1, %s, %s)"
)


class WithdrawalCase(AllocationCase):
    def stock(self, quantity, location_id=None, **extra):
        self.post("RECEIPT", [self.line(location_id or self.shelf, quantity, **extra)])
        return self.group(location_id=location_id)

    def wline(self, quantity, picks=None, location_id=None, **extra):
        values = {
            "item_id": self.item_id,
            "location_id": location_id or self.shelf,
            "quantity": quantity,
        }
        if picks is not None:
            values["picks"] = picks
        values.update(extra)
        return values

    def pick(self, group, quantity):
        return {"balance_id": str(group.pk), "quantity": quantity}

    def wdraft(self, lines, header=TRAINING, actor=None):
        return self.invoke(
            withdrawals.create_withdrawal, actor, header=dict(header), lines=lines
        ).body["withdrawal_id"]

    def submit(self, withdrawal_id, actor=None):
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        return self.invoke(
            withdrawals.post_withdrawal, actor, withdrawal_id=withdrawal_id, revision=row.revision
        ).body

    def lines_of(self, withdrawal_id):
        return list(
            InventoryWithdrawalLine.objects.filter(withdrawal_id=withdrawal_id).order_by(
                "line_number"
            )
        )


class WithdrawalCommandTests(WithdrawalCase):
    def test_a_draft_holds_nothing_and_posting_removes_the_confirmed_groups(self):
        group = self.stock(10)
        withdrawal_id = self.wdraft([self.wline(4, [self.pick(group, 4)])])
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertEqual((row.status, row.revision), ("DRAFT", 1))
        self.assertEqual(self.balance(self.shelf), 10)
        self.assertFalse(LedgerTransaction.objects.filter(transaction_type="WITHDRAWAL").exists())

        body = self.submit(withdrawal_id)
        row.refresh_from_db()
        self.assertEqual((row.status, row.revision), ("POSTED", 2))
        self.assertEqual(str(row.posted_transaction_id), body["transaction_id"])
        self.assertEqual(self.balance(self.shelf), 6)
        txn = row.posted_transaction
        self.assertEqual((txn.transaction_type, txn.destination), ("WITHDRAWAL", "TRAINING"))
        self.assertEqual(txn.recorded_at, row.posted_at)
        (ledger_line,) = LedgerLine.objects.filter(ledger_transaction=txn)
        self.assertEqual((ledger_line.balance_id, ledger_line.base_quantity), (group.pk, -4))
        (line,) = self.lines_of(withdrawal_id)
        self.assertEqual((line.removed, line.overdrawn, line.overdraw_discrepancy_id), (4, 0, None))
        self.assertEqual(
            list(
                InventoryWithdrawalEvent.objects.filter(withdrawal_id=withdrawal_id)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "POSTED"],
        )
        self.assertFalse(InventoryDiscrepancy.objects.exists())

    def test_a_line_with_usable_stock_needs_confirmed_groups_and_the_suggestion_can_be_kept(self):
        group = self.stock(10)
        self.assertEqual(
            self.refusal(withdrawals.create_withdrawal, header=TRAINING, lines=[self.wline(3)]),
            "SELECTION_REQUIRED",
        )
        suggested = self.picks(self.suggest(3))
        withdrawal_id = self.wdraft([self.wline(3, suggested)])
        (line,) = self.lines_of(withdrawal_id)
        self.assertFalse(line.physical_override)
        (pick,) = InventoryWithdrawalPick.objects.filter(line=line)
        self.assertEqual((pick.balance_id, pick.quantity), (group.pk, 3))

    def test_a_physical_choice_other_than_the_suggestion_is_recorded_as_an_override(self):
        first = self.dated(20, "FIRST")
        later = self.dated(40, "LATER")
        self.post(
            "RECEIPT",
            [self.line(self.shelf, 5, **first), self.line(self.shelf, 5, **later)],
        )
        chosen = self.group(**later)
        withdrawal_id = self.wdraft([self.wline(2, [self.pick(chosen, 2)])])
        (line,) = self.lines_of(withdrawal_id)
        self.assertTrue(line.physical_override)

    def test_picks_must_cover_the_line_and_never_name_a_group_twice(self):
        group = self.stock(10)
        self.assertEqual(
            self.refusal(
                withdrawals.create_withdrawal,
                header=TRAINING,
                lines=[self.wline(5, [self.pick(group, 3)])],
            ),
            "SELECTION_SHORT",
        )
        self.assertEqual(
            self.refusal(
                withdrawals.create_withdrawal,
                header=TRAINING,
                lines=[self.wline(2, [self.pick(group, 2)]), self.wline(1, [self.pick(group, 1)])],
            ),
            "DUPLICATE_STOCK_GROUP",
        )
        self.assertFalse(InventoryWithdrawal.objects.exists())

    def test_ac47_3_a_later_post_floors_at_zero_and_opens_an_overdraw_for_the_rest(self):
        group = self.stock(10)
        first = self.wdraft([self.wline(8, [self.pick(group, 8)])])
        second = self.wdraft([self.wline(8, [self.pick(group, 8)])])
        self.submit(first)
        self.assertEqual(self.balance(self.shelf), 2)

        body = self.submit(second)
        self.assertEqual(self.balance(self.shelf), 0)
        row = InventoryWithdrawal.objects.get(pk=second)
        self.assertEqual(row.status, "POSTED")
        (line,) = self.lines_of(second)
        self.assertEqual((line.quantity, line.base_quantity), (8, 8))
        self.assertEqual((line.removed, line.overdrawn), (2, 6))
        (pick,) = InventoryWithdrawalPick.objects.filter(line=line)
        self.assertEqual((pick.quantity, pick.removed), (8, 2))
        (ledger_line,) = LedgerLine.objects.filter(ledger_transaction_id=body["transaction_id"])
        self.assertEqual((ledger_line.base_quantity, ledger_line.quantity), (-2, 2))
        discrepancy = line.overdraw_discrepancy
        self.assertEqual(
            (discrepancy.kind, discrepancy.status, discrepancy.quantity),
            ("OVERDRAW", "OPEN", 6),
        )
        self.assertEqual(
            (discrepancy.location_id, discrepancy.item_id), (line.location_id, line.item_id)
        )
        self.assertEqual(str(discrepancy.source_transaction_id), body["transaction_id"])
        self.assertIn(f"withdrawal {second} line 1", discrepancy.summary)
        opened = InventoryDiscrepancyEvent.objects.get(discrepancy=discrepancy)
        self.assertEqual(opened.event_type, "OPENED")
        self.assertEqual(opened.command.command_type, "INVENTORY_WITHDRAWAL_POST")

    def test_ac47_3_concurrent_posts_of_the_same_stock_both_post_and_the_loser_overdraws(self):
        self.grant(self.supervisor, "ADMINISTRATOR")
        group = self.stock(10)
        first = self.wdraft([self.wline(8, [self.pick(group, 8)])])
        second = self.wdraft([self.wline(8, [self.pick(group, 8)])])

        def submit(args):
            withdrawal_id, actor = args
            try:
                return self.submit(withdrawal_id, actor)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(submit, ((first, self.admin), (second, self.supervisor))))
        self.assertEqual(self.balance(self.shelf), 0)
        results = sorted(
            (line.removed, line.overdrawn)
            for line in InventoryWithdrawalLine.objects.filter(withdrawal_id__in=(first, second))
        )
        self.assertEqual(results, [(2, 6), (8, 0)])
        (discrepancy,) = InventoryDiscrepancy.objects.all()
        self.assertEqual((discrepancy.kind, discrepancy.quantity), ("OVERDRAW", 6))

    @requires_module("vehicle_checks")
    def test_a_post_that_removes_nothing_is_posted_without_a_transaction(self):
        group = self.stock(5)
        draft = self.wdraft([self.wline(5, [self.pick(group, 5)])])
        self.post("WITHDRAWAL", [self.line(self.shelf, 5)])
        self.assertEqual(self.balance(self.shelf), 0)
        receipts = CommandReceipt.objects.count()
        transactions = LedgerTransaction.objects.count()
        checklist_rows = self.checklist_row_counts()

        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            body = withdrawals.post_withdrawal(withdrawal_id=draft, revision=1, **context).body
            replayed = withdrawals.post_withdrawal(withdrawal_id=draft, revision=1, **context)
        # The response names no transaction, since none was written, and a replay says the same.
        self.assertIsNone(body["transaction_id"])
        self.assertEqual(replayed.body, body)
        row = InventoryWithdrawal.objects.get(pk=draft)
        self.assertEqual(row.status, "POSTED")
        self.assertIsNone(row.posted_transaction_id)
        self.assertIsNotNone(row.posted_at)
        self.assertEqual(self.balance(self.shelf), 0)
        self.assertEqual(LedgerTransaction.objects.count(), transactions)
        (line,) = self.lines_of(draft)
        self.assertEqual((line.removed, line.overdrawn), (0, 5))
        discrepancy = line.overdraw_discrepancy
        self.assertEqual((discrepancy.kind, discrepancy.quantity), ("OVERDRAW", 5))
        self.assertIsNone(discrepancy.source_transaction_id)
        # Its origin is traceable through the posting command and the withdrawal it names.
        opened = InventoryDiscrepancyEvent.objects.get(discrepancy=discrepancy)
        posted = InventoryWithdrawalEvent.objects.get(withdrawal_id=draft, event_type="POSTED")
        self.assertEqual(opened.command_id, posted.command_id)
        self.assertEqual(posted.command.command_type, "INVENTORY_WITHDRAWAL_POST")
        self.assertIn(f"withdrawal {draft} line 1", discrepancy.summary)
        self.assertEqual(
            posted.snapshot["lines"][0]["overdraw_discrepancy_id"], str(discrepancy.pk)
        )
        self.assertEqual(CommandReceipt.objects.count(), receipts + 1)
        self.assertEqual(self.checklist_row_counts(), checklist_rows)

    def checklist_row_counts(self):
        from cya.vehicle_checks.testing import Deficiency

        return (Deficiency.objects.count(),)

    def test_a_line_without_stock_posts_entirely_as_an_overdraw(self):
        self.assertIsNone(self.balance(self.shelf))
        draft = self.wdraft([self.wline(3)])
        self.submit(draft)
        (line,) = self.lines_of(draft)
        self.assertEqual((line.removed, line.overdrawn), (0, 3))
        self.assertEqual(line.overdraw_discrepancy.quantity, 3)
        self.assertIsNone(InventoryWithdrawal.objects.get(pk=draft).posted_transaction_id)

    def test_a_retired_source_refuses_the_posting_even_when_nothing_would_be_removed(self):
        # A saved pick whose group is then drained to zero and its location retired: posting
        # would remove nothing, so only the all-lines location check can refuse it.
        retired = self.location("Synthetic old shelf")
        group = self.stock(2, retired)
        draft = self.wdraft([self.wline(2, [self.pick(group, 2)], location_id=retired)])
        self.post("WITHDRAWAL", [self.line(retired, 2)])
        self.assertEqual(self.balance(retired), 0)
        self.invoke(retire_location, location_id=retired)
        self.assertEqual(
            self.refusal(withdrawals.post_withdrawal, withdrawal_id=draft, revision=1),
            "LOCATION_RETIRED",
        )
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).status, "DRAFT")
        self.assertFalse(InventoryDiscrepancy.objects.exists())

    def test_an_inactive_item_is_not_withdrawn_even_from_an_earlier_draft(self):
        """CAT-1: an inactive item cannot be issued (issue #610 review). A draft saved while it
        was active is neither posted nor re-saved, and nothing is removed."""
        group = self.stock(5)
        draft = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        revision = CatalogItem.objects.get(pk=self.item_id).revision
        self.invoke(catalog.set_item_active, item_id=self.item_id, revision=revision, active=False)
        self.assertEqual(
            self.refusal(withdrawals.post_withdrawal, withdrawal_id=draft, revision=1),
            "CATALOG_ITEM_INACTIVE",
        )
        self.assertEqual(
            self.refusal(
                withdrawals.update_withdrawal,
                withdrawal_id=draft,
                revision=1,
                header=dict(TRAINING),
                lines=[self.wline(2, [self.pick(group, 2)])],
            ),
            "CATALOG_ITEM_INACTIVE",
        )
        self.assertEqual(
            self.refusal(
                withdrawals.create_withdrawal,
                header=dict(TRAINING),
                lines=[self.wline(1, [self.pick(group, 1)])],
            ),
            "CATALOG_ITEM_INACTIVE",
        )
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).status, "DRAFT")
        self.assertEqual(self.balance(self.shelf), 5)

    def test_a_line_that_confirmed_no_group_is_refused_once_stock_arrives(self):
        draft = self.wdraft([self.wline(3)])
        self.stock(5)
        self.assertEqual(
            self.refusal(withdrawals.post_withdrawal, withdrawal_id=draft, revision=1),
            "SELECTION_REQUIRED",
        )
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).status, "DRAFT")

    def test_posting_refuses_a_group_that_is_no_longer_usable(self):
        group = self.stock(5)
        draft = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("HELD",)):
            self.assertEqual(
                self.refusal(withdrawals.post_withdrawal, withdrawal_id=draft, revision=1),
                "STOCK_HELD",
            )
        with mock.patch("cya.inventory.stock.unusable_reasons", return_value=("EXPIRED",)):
            self.assertEqual(
                self.refusal(withdrawals.post_withdrawal, withdrawal_id=draft, revision=1),
                "STOCK_EXPIRED",
            )
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).status, "DRAFT")
        self.assertEqual(self.balance(self.shelf), 5)

    def test_drafts_are_edited_and_discarded_by_revision(self):
        group = self.stock(10)
        draft = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        self.invoke(
            withdrawals.update_withdrawal,
            withdrawal_id=draft,
            revision=1,
            header={"destination": "EVENT", "notes": "Synthetic standby"},
            lines=[self.wline(3, [self.pick(group, 3)])],
        )
        row = InventoryWithdrawal.objects.get(pk=draft)
        self.assertEqual(
            (row.destination, row.revision, row.notes), ("EVENT", 2, "Synthetic standby")
        )
        (line,) = self.lines_of(draft)
        self.assertEqual(line.quantity, 3)
        self.assertEqual(
            self.refusal(withdrawals.discard_withdrawal, withdrawal_id=draft, revision=1),
            "STALE_REVISION",
        )
        self.invoke(withdrawals.discard_withdrawal, withdrawal_id=draft, revision=2)
        row.refresh_from_db()
        self.assertEqual(row.status, "DISCARDED")
        self.assertEqual(
            self.refusal(withdrawals.post_withdrawal, withdrawal_id=draft, revision=3),
            "WITHDRAWAL_NOT_DRAFT",
        )
        self.assertEqual(self.balance(self.shelf), 10)

    @requires_module("vehicle_checks")
    def test_destinations_follow_their_rules(self):
        cases = (
            ({"destination": "OTHER"}, "DESTINATION_EXPLANATION_REQUIRED"),
            ({"destination": "TRAINING", "destination_text": "x"}, "INVALID_DESTINATION_TEXT"),
            ({"destination": "CUSTOM"}, "DESTINATION_REQUIRED"),
            ({"destination": "NOWHERE"}, "INVALID_DESTINATION"),
            ({"destination": "AMBULANCE"}, "AMBULANCE_NAME_REQUIRED"),
            (
                {"destination": "AMBULANCE", "vehicle_id": str(self.vehicles[0].pk)},
                "VEHICLE_NOT_OFFERED",
            ),
        )
        # Without vehicle checks the ambulance is named in text (MOV-4).
        with test_agency_modules({INVENTORY}, agency_id=self.org.pk):
            for header, reason in cases:
                with self.subTest(header=header):
                    self.assertEqual(
                        self.refusal(withdrawals.create_withdrawal, header=header, lines=[]),
                        reason,
                    )
            draft = self.wdraft([], {"destination": "AMBULANCE", "destination_text": "Medic 7"})
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).destination_text, "Medic 7")

    @requires_module("vehicle_checks")
    def test_with_vehicle_checks_an_ambulance_is_one_of_the_agencys_vehicles(self):
        with test_agency_modules({INVENTORY, VEHICLE_CHECKS}, agency_id=self.org.pk):
            self.assertEqual(
                self.refusal(
                    withdrawals.create_withdrawal,
                    header={"destination": "AMBULANCE", "destination_text": "Medic 7"},
                    lines=[],
                ),
                "VEHICLE_REQUIRED",
            )
            vehicle = self.vehicles[0]
            draft = self.wdraft([], {"destination": "AMBULANCE", "vehicle_id": str(vehicle.pk)})
            vehicle.active = False
            vehicle.save(update_fields=["active"])
            # A draft keeps the vehicle it names; a new draft cannot choose it.
            self.invoke(
                withdrawals.update_withdrawal,
                withdrawal_id=draft,
                revision=1,
                header={"destination": "AMBULANCE", "vehicle_id": str(vehicle.pk), "notes": "n"},
                lines=[],
            )
            self.assertEqual(
                self.refusal(
                    withdrawals.create_withdrawal,
                    header={"destination": "AMBULANCE", "vehicle_id": str(vehicle.pk)},
                    lines=[],
                ),
                "VEHICLE_INACTIVE",
            )

    def test_a_custom_destination_is_posted_with_its_name(self):
        destination_id = self.invoke(
            withdrawals.create_destination, name="Synthetic county fair", sort_order=1
        ).body["destination_id"]
        group = self.stock(4)
        draft = self.wdraft(
            [self.wline(1, [self.pick(group, 1)])],
            {"destination": "CUSTOM", "custom_destination_id": destination_id},
        )
        body = self.submit(draft)
        txn = LedgerTransaction.objects.get(pk=body["transaction_id"])
        self.assertEqual(
            (txn.destination, txn.destination_text), ("CUSTOM", "Synthetic county fair")
        )

    def test_withdrawing_needs_withdraw_and_view_stock_at_every_line_location(self):
        group = self.stock(4)
        line = self.wline(1, [self.pick(group, 1)])
        with self.assertRaises(CommandDenied):
            self.invoke(
                withdrawals.create_withdrawal, self.supervisor, header=TRAINING, lines=[line]
            )
        self.allow("withdraw", self.shelf)
        with self.assertRaises(CommandDenied):
            self.invoke(
                withdrawals.create_withdrawal, self.supervisor, header=TRAINING, lines=[line]
            )
        self.allow("view_stock", self.shelf)
        draft = self.wdraft([line], actor=self.supervisor)
        self.assertTrue(InventoryWithdrawal.objects.filter(pk=draft).exists())
        self.assertTrue(
            AuditEvent.objects.filter(target_type="INVENTORY_WITHDRAWAL", target_id=draft).exists()
        )

    def test_replaying_an_operation_id_returns_the_original_result(self):
        group = self.stock(4)
        draft = self.wdraft([self.wline(1, [self.pick(group, 1)])])
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first = withdrawals.post_withdrawal(withdrawal_id=draft, revision=1, **context)
            again = withdrawals.post_withdrawal(withdrawal_id=draft, revision=1, **context)
        self.assertEqual(first.body, again.body)
        self.assertEqual(self.balance(self.shelf), 3)
        self.assertEqual(LedgerTransaction.objects.filter(transaction_type="WITHDRAWAL").count(), 1)

    def test_another_agencys_item_or_withdrawal_is_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = CatalogItem.objects.create(
            organization=other,
            internal_id="GLV-1",
            name="Other glove",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="CONSUMABLE",
            lot_policy="OPTIONAL",
            expiry_policy="OPTIONAL",
        )
        self.assertIn(
            self.refusal(
                withdrawals.create_withdrawal,
                header=TRAINING,
                lines=[self.wline(1, item_id=str(foreign.pk))],
            ),
            {"CATALOG_ITEM_NOT_FOUND", "ITEM_NOT_FOUND"},
        )
        self.assertEqual(
            self.refusal(withdrawals.post_withdrawal, withdrawal_id=str(uuid4()), revision=1),
            "WITHDRAWAL_NOT_FOUND",
        )
        self.assertFalse(InventoryWithdrawal.objects.exists())


class DestinationTests(WithdrawalCase):
    def test_destinations_are_named_once_renamed_and_deactivated_with_history(self):
        created = self.invoke(withdrawals.create_destination, name="Synthetic fair", sort_order=2)
        destination_id = created.body["destination_id"]
        self.assertEqual(
            self.refusal(withdrawals.create_destination, name="SYNTHETIC FAIR"),
            "DESTINATION_NAME_TAKEN",
        )
        self.invoke(
            withdrawals.update_destination,
            destination_id=destination_id,
            revision=1,
            name="Synthetic county fair",
            active=False,
            sort_order=3,
        )
        row = InventoryDestination.objects.get(pk=destination_id)
        self.assertEqual(
            (row.name, row.active, row.sort_order, row.revision),
            ("Synthetic county fair", False, 3, 2),
        )
        self.assertEqual(
            list(
                InventoryDestinationEvent.objects.filter(destination=row)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "UPDATED"],
        )
        self.assertEqual(
            self.refusal(
                withdrawals.create_withdrawal,
                header={"destination": "CUSTOM", "custom_destination_id": destination_id},
                lines=[],
            ),
            "DESTINATION_INACTIVE",
        )
        self.assertEqual(
            [d.pk for d in withdrawals.destinations(self.org.pk, active_only=True)], []
        )

    def test_managing_destinations_needs_inventory_settings_at_the_root(self):
        with self.assertRaises(CommandDenied):
            self.invoke(withdrawals.create_destination, self.supervisor, name="Synthetic fair")
        self.allow("inventory_settings")
        self.invoke(withdrawals.create_destination, self.supervisor, name="Synthetic fair")


class WithdrawalDatabaseTests(WithdrawalCase):
    def assertRefused(self, sql, params=()):
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, params)

    def in_flight_create(self, user=None):
        """A new withdrawal id and the receipt of a running create command by ``user`` (the
        administrator by default) naming it, as run_command appends it before the command writes
        the header; the caller must be in a transaction."""
        withdrawal_id = new_id()
        receipt = create_command_in_flight(
            organization=self.org,
            user=user or self.admin,
            command_type="INVENTORY_WITHDRAWAL_CREATE",
            response_body={"withdrawal_id": withdrawal_id},
        )
        return withdrawal_id, receipt

    def test_a_named_destination_carries_no_free_text(self):
        # Codex finding on a563cb73: a raw header insert under its create command's receipt
        # must still be refused text on a destination whose kind uses none; posting would
        # otherwise carry it into the ledger.
        for destination in ("TRAINING", "STATION", "EVENT", "DONATION"):
            with (
                self.subTest(destination),
                self.assertRaisesMessage(DatabaseError, "inv_withdrawal_dest_detail"),
                transaction.atomic(),
            ):
                withdrawal_id, receipt = self.in_flight_create()
                with connection.cursor() as cursor:
                    cursor.execute(
                        INSERT_WITHDRAWAL,
                        [
                            withdrawal_id,
                            self.org.pk,
                            destination,
                            "Synthetic unsupported text",
                            self.admin.pk,
                            receipt.recorded_at,
                        ],
                    )
        # The same header without text is accepted.
        with transaction.atomic():
            withdrawal_id, receipt = self.in_flight_create()
            InventoryWithdrawal.objects.create(
                id=withdrawal_id,
                organization=self.org,
                destination="TRAINING",
                created_by=self.admin,
                created_at=receipt.recorded_at,
            )

    def test_a_withdrawal_is_inserted_only_by_its_create_command_its_creator_and_time(self):
        # Issue #684: the header's creator and creation time are its create command's actor and
        # recorded_at, and the update trigger keeps them.
        refused = "a new withdrawal needs its create command"

        def insert(withdrawal_id, created_by, created_at):
            with connection.cursor() as cursor:
                cursor.execute(
                    INSERT_WITHDRAWAL,
                    [withdrawal_id, self.org.pk, "TRAINING", "", created_by.pk, created_at],
                )

        # No command: neither the ORM nor raw SQL inserts a withdrawal.
        with self.assertRaisesMessage(DatabaseError, refused), transaction.atomic():
            InventoryWithdrawal.objects.create(
                organization=self.org,
                destination="TRAINING",
                created_by=self.admin,
                created_at=timezone.now(),
            )
        with self.assertRaisesMessage(DatabaseError, refused), transaction.atomic():
            insert(new_id(), self.admin, timezone.now())
        # Under a running create command, another creator of the same agency, another time,
        # another id or another command's receipt is refused.
        for label, change in (
            ("another creator", lambda w, r: (w, self.crew, r.recorded_at)),
            ("another time", lambda w, r: (w, self.admin, r.recorded_at + timedelta(seconds=1))),
            ("another id", lambda w, r: (new_id(), self.admin, r.recorded_at)),
        ):
            with (
                self.subTest(label),
                self.assertRaisesMessage(DatabaseError, refused),
                transaction.atomic(),
            ):
                withdrawal_id, receipt = self.in_flight_create()
                insert(*change(withdrawal_id, receipt))
        # The command's own id, actor and time are accepted.
        with transaction.atomic():
            withdrawal_id, receipt = self.in_flight_create(self.crew)
            insert(withdrawal_id, self.crew, receipt.recorded_at)
        row = InventoryWithdrawal.objects.get(pk=withdrawal_id)
        self.assertEqual((row.created_by_id, row.created_at), (self.crew.pk, receipt.recorded_at))
        # The create command still writes its header.
        draft = self.wdraft([self.wline(1)])
        row = InventoryWithdrawal.objects.get(pk=draft)
        command = CommandReceipt.objects.get(
            command_type="INVENTORY_WITHDRAWAL_CREATE", response_body__withdrawal_id=draft
        )
        self.assertEqual(
            (row.created_by_id, row.created_at), (command.actor_user_id, command.recorded_at)
        )

    def test_the_database_keeps_posted_withdrawals_lines_picks_and_history_unchanged(self):
        group = self.stock(4)
        draft = self.wdraft([self.wline(1, [self.pick(group, 1)])])
        self.submit(draft)
        (line,) = self.lines_of(draft)
        for sql, params in (
            ("UPDATE inventory_withdrawal SET notes='x', revision=revision+1 WHERE id=%s", [draft]),
            ("DELETE FROM inventory_withdrawal WHERE id=%s", [draft]),
            ("UPDATE inventory_withdrawal_line SET quantity=2 WHERE id=%s", [line.pk]),
            ("DELETE FROM inventory_withdrawal_line WHERE id=%s", [line.pk]),
            ("UPDATE inventory_withdrawal_pick SET quantity=2 WHERE line_id=%s", [line.pk]),
            ("DELETE FROM inventory_withdrawal_pick WHERE line_id=%s", [line.pk]),
            ("UPDATE inventory_withdrawal_event SET sequence=9 WHERE withdrawal_id=%s", [draft]),
            ("DELETE FROM inventory_withdrawal_event WHERE withdrawal_id=%s", [draft]),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)

    def test_the_database_refuses_a_posting_record_that_does_not_match_its_picks(self):
        group = self.stock(4)
        draft = self.wdraft([self.wline(2, [self.pick(group, 2)])])
        (line,) = self.lines_of(draft)
        # Results are set once and must add up; a line cannot be posted with picks unset.
        self.assertRefused(
            "UPDATE inventory_withdrawal_line SET removed=2, overdrawn=0 WHERE id=%s", [line.pk]
        )
        self.assertRefused(
            "UPDATE inventory_withdrawal SET status='POSTED', posted_at=NOW(6), "
            "revision=revision+1 WHERE id=%s",
            [draft],
        )
        self.assertRefused(
            "UPDATE inventory_withdrawal_pick SET balance_id=%s WHERE line_id=%s",
            [str(self.stock(1, self.cabinet).pk), line.pk],
        )

    def test_an_overdrawn_line_needs_its_overdraw_discrepancy(self):
        # MOV-6, DSC-1: inv_withdrawal_line_overdraw. Inside the real posting command (so the
        # command guards admit the write), a line saved overdrawn without its discrepancy is
        # refused and the whole posting rolls back.
        draft = self.wdraft([self.wline(3)])
        with (
            mock.patch(
                "cya.inventory.withdrawals.discrepancies.open_discrepancy", return_value=None
            ),
            self.assertRaises(DatabaseError),
        ):
            self.submit(draft)
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).status, "DRAFT")
        self.assertFalse(InventoryDiscrepancy.objects.exists())
        self.submit(draft)
        (posted,) = self.lines_of(draft)
        self.assertEqual((posted.overdrawn, posted.overdraw_discrepancy.quantity), (3, 3))

    def test_rows_change_only_through_their_commands(self):
        destination_id = self.invoke(withdrawals.create_destination, name="Synthetic fair").body[
            "destination_id"
        ]
        group = self.stock(4)
        draft = self.wdraft([self.wline(1, [self.pick(group, 1)])])
        (line,) = self.lines_of(draft)
        for sql, params in (
            (
                "UPDATE inventory_destination SET name='Renamed', active=FALSE, "
                "revision=revision+1 WHERE id=%s",
                [destination_id],
            ),
            (
                "UPDATE inventory_withdrawal SET notes='x', revision=revision+1 WHERE id=%s",
                [draft],
            ),
            (
                "UPDATE inventory_withdrawal SET status='DISCARDED', revision=revision+1 "
                "WHERE id=%s",
                [draft],
            ),
            ("DELETE FROM inventory_withdrawal_pick WHERE line_id=%s", [line.pk]),
            ("DELETE FROM inventory_withdrawal_line WHERE id=%s", [line.pk]),
        ):
            with self.subTest(sql=sql):
                self.assertRefused(sql, params)
        self.assertEqual(InventoryDestination.objects.get(pk=destination_id).name, "Synthetic fair")
        row = InventoryWithdrawal.objects.get(pk=draft)
        self.assertEqual((row.status, row.revision, row.notes), ("DRAFT", 1, ""))

    def test_a_pick_must_be_a_group_of_its_lines_item_and_location(self):
        self.stock(4)
        cabinet = self.stock(3, self.cabinet)
        draft = self.wdraft([self.wline(1, [self.pick(self.group(), 1)])])
        (line,) = self.lines_of(draft)
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryWithdrawalPick.objects.create(
                organization=self.org, line=line, pick_number=2, balance=cabinet, quantity=1
            )

    def test_events_are_written_only_by_their_commands(self):
        draft = self.wdraft([])
        event = InventoryWithdrawalEvent.objects.get(withdrawal_id=draft)
        event.pk = new_id()
        event.sequence = 2
        event.event_type = "UPDATED"
        with self.assertRaises(DatabaseError), transaction.atomic():
            event.save(force_insert=True)


class WithdrawalPageTests(WithdrawalCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        path = "/inventory/withdrawals/"
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_a_saved_ambiguous_item_stays_selected_in_its_draft(self):
        group = self.stock(2)
        duplicate = self.create_item(internal_id="GLV-2")
        draft = self.wdraft([self.wline(1, [self.pick(group, 1)])])

        page = self.call(withdrawal_detail, self.admin, withdrawal_id=draft)

        self.assertContains(page, "current draft item with an ambiguous label")
        self.assertContains(page, f'value="{self.item_id}" selected')
        self.assertNotContains(page, f'value="{duplicate}"')

    def test_the_list_and_pages_show_only_what_the_user_may_see(self):
        response = self.call(withdrawal_list, self.supervisor)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_WITHDRAWALS", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertEqual(self.call(withdrawal_new, self.supervisor).status_code, 403)
        group = self.stock(4)
        draft = self.wdraft([self.wline(1, [self.pick(group, 1)])])
        posted = self.wdraft([self.wline(1, [self.pick(group, 1)])])
        self.submit(posted)
        # IAZ-5: without a right the withdrawal is absent, not redacted.
        for withdrawal_id in (draft, posted):
            with self.subTest(withdrawal_id=withdrawal_id), self.assertRaises(Http404):
                self.call(withdrawal_detail, self.supervisor, withdrawal_id=withdrawal_id)
        self.allow("view_stock", self.shelf)
        listed = self.call(withdrawal_list, self.supervisor, data={"show": "posted"})
        self.assertContains(listed, f"/inventory/withdrawals/{posted}/")
        self.assertEqual(
            self.call(withdrawal_detail, self.supervisor, withdrawal_id=posted).status_code, 200
        )
        # A draft is seen only by those who may edit it.
        with self.assertRaises(Http404):
            self.call(withdrawal_detail, self.supervisor, withdrawal_id=draft)
        self.allow("withdraw", self.shelf)
        page = self.call(withdrawal_detail, self.supervisor, withdrawal_id=draft)
        self.assertEqual(page.status_code, 200)

    def test_a_drafts_history_hides_earlier_lines_the_viewer_may_not_see(self):
        """A line moved from a location the viewer may not view to one they may edit at
        leaves no trace of the first in the still-DRAFT history (IAZ-5, issue #610 review)."""
        self.post("RECEIPT", [self.line(self.cabinet, 3, lot="CABLOT7")])
        hidden = self.group(location_id=self.cabinet, lot="CABLOT7")
        shown = self.stock(4)
        draft = self.wdraft([self.wline(1, [self.pick(hidden, 1)], location_id=self.cabinet)])
        self.invoke(
            withdrawals.update_withdrawal,
            withdrawal_id=draft,
            revision=1,
            header=dict(TRAINING),
            lines=[self.wline(1, [self.pick(shown, 1)])],
        )
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).status, "DRAFT")
        self.allow("view_stock", self.shelf)
        self.allow("withdraw", self.shelf)
        page = self.call(withdrawal_detail, self.supervisor, withdrawal_id=draft)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, StorageLocation.objects.get(pk=self.shelf).name)
        self.assertNotContains(page, StorageLocation.objects.get(pk=self.cabinet).name)
        self.assertNotContains(page, "CABLOT7")
        # The Administrator, who may view both, sees the earlier line.
        self.assertContains(
            self.call(withdrawal_detail, self.admin, withdrawal_id=draft), "CABLOT7"
        )

    def test_a_user_drafts_with_the_suggested_groups_and_posts_from_the_pages(self):
        group = self.stock(6)
        self.assertEqual(self.call(withdrawal_new, self.admin).status_code, 200)
        data = {
            "destination": "TRAINING",
            "row_count": "1",
            "line-0-target": self.item_id,
            "line-0-quantity": "4",
            "line-0-location": self.shelf,
            "action": "save",
        }
        created = self.call(withdrawal_new, self.admin, "post", data)
        self.assertEqual(created.status_code, 302)
        row = InventoryWithdrawal.objects.get()
        (line,) = self.lines_of(row.pk)
        (pick,) = InventoryWithdrawalPick.objects.filter(line=line)
        self.assertEqual((pick.balance_id, pick.quantity), (group.pk, 4))
        self.assertFalse(line.physical_override)
        page = self.call(withdrawal_detail, self.admin, withdrawal_id=str(row.pk))
        self.assertContains(page, "L1")
        posted = self.call(
            withdrawal_detail,
            self.admin,
            "post",
            {"action": "post", "revision": "1"},
            withdrawal_id=str(row.pk),
        )
        self.assertEqual(posted.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.status, "POSTED")
        self.assertEqual(self.balance(self.shelf), 2)
        again = self.call(
            withdrawal_detail,
            self.admin,
            "post",
            {"action": "discard", "revision": "2"},
            withdrawal_id=str(row.pk),
        )
        self.assertEqual(again.status_code, 403)

    def test_an_unknown_action_or_malformed_revision_changes_nothing(self):
        draft = self.wdraft([])
        for data in ({"action": "explode"}, {"action": "post", "revision": "x"}):
            with self.subTest(data=data):
                response = self.call(
                    withdrawal_detail, self.admin, "post", data, withdrawal_id=draft
                )
                self.assertEqual(response.status_code, 400)
        self.assertEqual(InventoryWithdrawal.objects.get(pk=draft).status, "DRAFT")

    def test_destinations_are_managed_from_their_page_with_inventory_settings(self):
        self.assertEqual(self.call(destination_list, self.supervisor).status_code, 403)
        created = self.call(
            destination_list,
            self.admin,
            "post",
            {"action": "create", "name": "Synthetic fair", "sort_order": "2"},
        )
        self.assertIn(created.status_code, (200, 302))
        row = InventoryDestination.objects.get()
        self.assertEqual((row.name, row.sort_order, row.active), ("Synthetic fair", 2, True))
        malformed = self.call(
            destination_list,
            self.admin,
            "post",
            {
                "action": "update",
                "destination_id": str(row.pk),
                "revision": "1",
                "name": "Synthetic fair",
                "sort_order": "2",
                "active": "",
            },
        )
        self.assertEqual(malformed.status_code, 400)
        row.refresh_from_db()
        self.assertTrue(row.active)
        self.assertContains(self.call(destination_list, self.admin), "Synthetic fair")
