"""Stock thresholds and replenishment suggestions (SPEC 10.11 RPL-1 to RPL-3, LOT-4, IAZ-5, AUD-4;
issue #600)."""

import datetime
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory
from django.urls import reverse

from cya.accounts.fields import new_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.inventory import catalog, holds, thresholds
from cya.inventory.commands import create_location
from cya.inventory.models import (
    CatalogVariant,
    InventoryTransfer,
    StockThreshold,
    StockThresholdEvent,
)
from cya.inventory.stock_views import stock_list
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.tests.test_ledger import SERVICE
from cya.inventory.threshold_views import (
    replenishment,
    threshold_detail,
    threshold_list,
    threshold_new,
)
from cya.inventory.transfer_views import transfer_new
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.transfers import dispatch_two_stage_transfer

LATER_LOT = {"lot": "L2", "expiry": "2031-01-31"}


class ThresholdCase(AllocationCase):
    def child(self, name, parent_id, kind="ORDINARY"):
        return self.invoke(create_location, name=name, parent_id=parent_id, kind=kind).body[
            "location_id"
        ]

    def put(self, actor=None, **overrides):
        """Set a threshold through its command; returns the response body."""
        values = {
            "scope": "DIRECT",
            "location_id": self.shelf,
            "item_id": self.item_id,
            "minimum": 1,
            "revision": 0,
        }
        values.update(overrides)
        if values["scope"] == "AGENCY":
            values.pop("location_id", None)
        return self.invoke(thresholds.set_threshold, actor, **values).body

    def put_refused(self, actor=None, **overrides):
        values = {
            "scope": "DIRECT",
            "location_id": self.shelf,
            "item_id": self.item_id,
            "minimum": 1,
            "revision": 0,
        }
        values.update(overrides)
        return self.refusal(thresholds.set_threshold, actor, **values)

    def receive(self, location_id, quantity, **extra):
        self.post("RECEIPT", [self.line(location_id, quantity, **extra)])

    def book(self, today=None):
        return thresholds.Book(self.org, today=today)

    def state_of(self, threshold_id, today=None):
        return self.book(today).by_id[threshold_id]

    def suggested(self, actor=None):
        _short, rows = thresholds.suggest(actor or self.admin)
        return [
            (
                row.kind,
                str(row.source.pk) if row.source else None,
                str(row.destination.pk) if row.destination else None,
                str(row.variant.pk) if row.variant else None,
                row.quantity,
            )
            for row in rows
        ]


class ThresholdCommandTests(ThresholdCase):
    def test_a_threshold_is_set_audited_and_evaluated(self):
        body = self.put(minimum=5, target=10, maximum=20, reason="Synthetic par level")
        self.assertEqual((body["revision"], body["event_type"]), (1, "SET"))
        threshold = StockThreshold.objects.get(pk=body["threshold_id"])
        self.assertEqual(threshold.threshold_key, f"DIRECT:{self.shelf}:{self.item_id}:-")
        audit = AuditEvent.objects.get(action="STOCK_THRESHOLD_SET", outcome="SUCCEEDED")
        self.assertEqual(
            (audit.target_type, str(audit.target_id)), ("STOCK_THRESHOLD", body["threshold_id"])
        )
        state = self.state_of(body["threshold_id"])
        self.assertEqual((state.usable, state.status), (0, thresholds.BELOW_MINIMUM))
        self.receive(self.shelf, 12)
        state = self.state_of(body["threshold_id"])
        self.assertEqual((state.usable, state.status), (12, thresholds.WITHIN))

    def test_each_refusal_has_its_reason(self):
        other_item = self.create_item(internal_id="GLV-2", name="Synthetic other glove")
        self.invoke(
            catalog.create_variant,
            item_id=other_item,
            values={"internal_id": "GLV-2-S", "attributes": {"Size": "S"}},
        )
        foreign_variant = CatalogVariant.objects.get(internal_id="GLV-2-S").pk
        service = self.create_item(internal_id="SVC-1", name="Synthetic service", **SERVICE)
        quarantine = self.location("Synthetic quarantine", kind="QUARANTINE")
        cases = [
            ({"minimum": None}, "NO_LEVEL_SET"),
            ({"minimum": 10, "target": 5}, "INVALID_LEVELS"),
            ({"target": 9, "maximum": 8}, "INVALID_LEVELS"),
            ({"minimum": -1}, "INVALID_LEVELS"),
            ({"minimum": True}, "INVALID_LEVELS"),
            ({"minimum": "3"}, "INVALID_LEVELS"),
            ({"location_id": quarantine}, "LOCATION_NOT_ELIGIBLE"),
            ({"variant_id": str(foreign_variant)}, "VARIANT_NOT_OF_ITEM"),
            ({"item_id": service}, "ITEM_NOT_STOCKED"),
            ({"item_id": str(uuid4())}, "CATALOG_ITEM_NOT_FOUND"),
            ({"location_id": str(uuid4())}, "LOCATION_NOT_FOUND"),
            ({"scope": "NEARBY"}, "INVALID_THRESHOLD_SCOPE"),
            ({"scope": "DIRECT", "location_id": None}, "INVALID_THRESHOLD_SCOPE"),
            ({"revision": 3}, "STALE_REVISION"),
        ]
        for overrides, reason in cases:
            with self.subTest(reason=reason, overrides=overrides):
                self.assertEqual(self.put_refused(**overrides), reason)
        # An agency threshold names no location.
        self.assertEqual(
            self.refusal(
                thresholds.set_threshold,
                scope="AGENCY",
                location_id=self.shelf,
                item_id=self.item_id,
                minimum=1,
                revision=0,
            ),
            "INVALID_THRESHOLD_SCOPE",
        )
        # One threshold per key: a second first SET is stale.
        self.put()
        self.assertEqual(self.put_refused(), "STALE_REVISION")
        self.assertEqual(StockThreshold.objects.count(), 1)

    def test_setting_needs_manage_stock_where_it_applies(self):
        with self.assertRaises(CommandDenied):
            self.put(self.supervisor)
        self.allow("manage_stock", self.shelf)
        body = self.put(self.supervisor, minimum=2)
        with self.assertRaises(CommandDenied):
            self.put(self.supervisor, location_id=self.cabinet)
        with self.assertRaises(CommandDenied):
            self.put(self.supervisor, scope="AGENCY")
        with self.assertRaises(CommandDenied):
            self.invoke(
                thresholds.clear_threshold,
                self.supervisor,
                threshold_id=self.put(scope="AGENCY")["threshold_id"],
                revision=1,
            )
        self.invoke(
            thresholds.clear_threshold,
            self.supervisor,
            threshold_id=body["threshold_id"],
            revision=1,
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action="STOCK_THRESHOLD_SET", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action="STOCK_THRESHOLD_CLEAR", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )

    def test_history_set_revise_clear_and_set_again(self):
        threshold_id = self.put(minimum=5, target=10)["threshold_id"]
        self.put(minimum=6, target=12, maximum=20, revision=1, reason="Synthetic revision")
        self.invoke(
            thresholds.clear_threshold, threshold_id=threshold_id, revision=2, reason="Not stocked"
        )
        self.assertIsNone(self.state_of(threshold_id).status)
        self.assertFalse(self.state_of(threshold_id).active)
        self.assertEqual(
            self.refusal(thresholds.clear_threshold, threshold_id=threshold_id, revision=3),
            "THRESHOLD_NOT_SET",
        )
        self.assertEqual(
            self.refusal(thresholds.clear_threshold, threshold_id=threshold_id, revision=2),
            "STALE_REVISION",
        )
        self.put(minimum=1, revision=3)
        events = list(
            StockThresholdEvent.objects.filter(threshold_id=threshold_id).order_by("sequence")
        )
        self.assertEqual(
            [(e.sequence, e.event_type, e.minimum, e.target, e.maximum) for e in events],
            [
                (1, "SET", 5, 10, None),
                (2, "SET", 6, 12, 20),
                (3, "CLEARED", None, None, None),
                (4, "SET", 1, None, None),
            ],
        )
        self.assertEqual(StockThreshold.objects.count(), 1)
        state = self.state_of(threshold_id)
        self.assertEqual((state.revision, state.minimum, state.target), (4, 1, None))
        audits = AuditEvent.objects.filter(target_type="STOCK_THRESHOLD", outcome="SUCCEEDED")
        self.assertEqual(audits.count(), 4)
        cleared = audits.get(action="STOCK_THRESHOLD_CLEAR")
        self.assertEqual(cleared.prior_snapshot["values"]["maximum"], 20)

    def test_a_replayed_operation_writes_nothing_more(self):
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first = thresholds.set_threshold(
                scope="AGENCY", item_id=self.item_id, minimum=3, revision=0, **context
            )
            second = thresholds.set_threshold(
                scope="AGENCY", item_id=self.item_id, minimum=3, revision=0, **context
            )
        self.assertEqual(first.body, second.body)
        self.assertEqual(StockThresholdEvent.objects.count(), 1)

    def test_a_receipt_is_never_refused_by_a_threshold(self):
        threshold_id = self.put(scope="AGENCY", maximum=5)["threshold_id"]
        self.receive(self.shelf, 50)
        self.assertEqual(self.balance(self.shelf), 50)
        self.assertEqual(self.state_of(threshold_id).status, thresholds.ABOVE_MAXIMUM)

    def test_two_concurrent_first_sets_leave_one_threshold(self):
        self.grant(self.supervisor, "ADMINISTRATOR")

        def first_set(actor):
            try:
                return self.put(actor, scope="AGENCY", minimum=4)
            except Exception as error:  # noqa: BLE001 - the loser's refusal is the result
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(first_set, (self.admin, self.supervisor)))
        winners = [result for result in results if isinstance(result, dict)]
        losers = [result for result in results if not isinstance(result, dict)]
        self.assertEqual(len(winners), 1, results)
        self.assertIsInstance(losers[0], CommandRefused)
        self.assertEqual(losers[0].reason_code, "STALE_REVISION")
        self.assertEqual(StockThreshold.objects.count(), 1)
        self.assertEqual(StockThresholdEvent.objects.count(), 1)


class ThresholdEvaluationTests(ThresholdCase):
    def test_status_skips_unset_levels(self):
        cases = [
            ((3, 5, 10, 12), thresholds.BELOW_MINIMUM),
            ((7, 5, 10, 12), thresholds.BELOW_TARGET),
            ((11, 5, 10, 12), thresholds.WITHIN),
            ((13, 5, 10, 12), thresholds.ABOVE_MAXIMUM),
            ((0, None, 1, None), thresholds.BELOW_TARGET),
            ((99, 5, None, None), thresholds.WITHIN),
            ((6, None, None, 5), thresholds.ABOVE_MAXIMUM),
        ]
        for (usable, minimum, target, maximum), expected in cases:
            with self.subTest(usable=usable):
                self.assertEqual(thresholds.status_of(usable, minimum, target, maximum), expected)

    def test_each_scope_counts_usable_stock_once(self):
        station = self.location("Synthetic station")
        bay = self.child("Synthetic bay", station)
        bin_id = self.child("Synthetic bin", bay)
        quarantine = self.child("Synthetic station quarantine", station, kind="QUARANTINE")
        self.receive(station, 4)
        self.receive(bay, 3)
        self.receive(bin_id, 2)
        self.receive(self.cabinet, 5)
        self.receive(station, 2, **LATER_LOT)
        direct = self.put(location_id=bay)["threshold_id"]
        subtree = self.put(scope="SUBTREE", location_id=station)["threshold_id"]
        agency = self.put(scope="AGENCY")["threshold_id"]
        book = self.book()
        self.assertEqual([book.by_id[key].usable for key in (direct, subtree, agency)], [3, 11, 16])
        # Partly held: a quantity hold of one unit leaves the rest of the group usable.
        self.invoke(
            holds.place_hold,
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=bin_id,
            item_id=self.item_id,
            quantity=1,
            reason="Synthetic partial hold",
        )
        # Quarantined stock is counted nowhere, even inside the subtree.
        self.post("TRANSFER", [self.line(self.cabinet, 1, destination_location_id=quarantine)])
        book = self.book()
        self.assertEqual([book.by_id[key].usable for key in (direct, subtree, agency)], [3, 10, 14])
        # Wholly held: an item hold on the bay.
        self.invoke(
            holds.place_hold,
            target_kind="ITEM",
            scope="LOCATION",
            location_id=bay,
            item_id=self.item_id,
            reason="Synthetic bay hold",
        )
        book = self.book()
        # The bay hold covers the bay and the bin beneath it.
        self.assertEqual([book.by_id[key].usable for key in (direct, subtree, agency)], [0, 6, 10])
        # Expired: lot L1 expires 2030-01-31; L2 is still usable the next day.
        book = self.book(today=datetime.date(2030, 2, 1))
        self.assertEqual([book.by_id[key].usable for key in (direct, subtree, agency)], [0, 2, 2])

    def test_stock_in_transit_is_not_usable(self):
        transfer = dispatch_two_stage_transfer(
            organization=self.org, context=lambda: self.context(self.admin), quantity=3
        )
        item_id = str(transfer.lines.first().item_id)
        threshold_id = self.put(scope="AGENCY", item_id=item_id, minimum=1)["threshold_id"]
        state = self.state_of(threshold_id)
        self.assertEqual((state.usable, state.status), (0, thresholds.BELOW_MINIMUM))

    def test_a_parent_threshold_sums_its_variants(self):
        small = self.add_variant(self.item_id, "GLV-1-S", {"Size": "S"})
        large = self.add_variant(self.item_id, "GLV-1-L", {"Size": "L"})
        self.receive(self.shelf, 3, variant_id=small)
        self.receive(self.shelf, 4, variant_id=large)
        parent = self.put()["threshold_id"]
        variant = self.put(variant_id=small)["threshold_id"]
        book = self.book()
        self.assertEqual((book.by_id[parent].usable, book.by_id[variant].usable), (7, 3))

    def test_a_parent_threshold_without_variants_counts_the_item(self):
        self.receive(self.shelf, 6)
        parent = self.put()["threshold_id"]
        self.assertEqual(self.state_of(parent).usable, 6)


class SuggestionTests(ThresholdCase):
    def test_transfers_come_before_purchases_and_sources_keep_their_target(self):
        self.receive(self.shelf, 2)
        self.receive(self.cabinet, 10)
        self.put(minimum=5, target=10)
        self.put(location_id=self.cabinet, target=6)
        self.assertEqual(
            self.suggested(),
            [
                ("TRANSFER", self.cabinet, self.shelf, None, 4),
                ("PURCHASE", None, self.shelf, None, 4),
            ],
        )

    def test_a_source_needs_a_target_or_maximum(self):
        self.receive(self.shelf, 2)
        self.receive(self.cabinet, 10)
        self.put(minimum=5, target=10)
        self.put(location_id=self.cabinet, minimum=1)
        self.assertEqual(self.suggested(), [("PURCHASE", None, self.shelf, None, 8)])

    def test_held_stock_is_never_offered(self):
        self.receive(self.shelf, 2)
        self.receive(self.cabinet, 10)
        self.put(minimum=5, target=10)
        self.put(location_id=self.cabinet, minimum=None, target=0)
        self.invoke(
            holds.place_hold,
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=self.cabinet,
            item_id=self.item_id,
            quantity=7,
            reason="Synthetic hold",
        )
        self.assertEqual(
            self.suggested(),
            [
                ("TRANSFER", self.cabinet, self.shelf, None, 3),
                ("PURCHASE", None, self.shelf, None, 5),
            ],
        )

    def test_an_agency_threshold_is_only_bought(self):
        self.receive(self.cabinet, 12)
        self.put(location_id=self.cabinet, target=2)
        self.put(scope="AGENCY", minimum=20, target=30)
        self.assertEqual(self.suggested(), [("PURCHASE", None, None, None, 18)])

    def test_hidden_sources_fall_into_the_purchase(self):
        self.receive(self.shelf, 2)
        self.receive(self.cabinet, 10)
        self.put(minimum=5, target=10)
        self.put(location_id=self.cabinet, target=6)
        self.allow("view_stock", self.shelf)
        self.allow("manage_stock", self.shelf)
        self.assertEqual(self.suggested(self.supervisor), [("PURCHASE", None, self.shelf, None, 8)])
        # A user who sees neither location sees no suggestion at all.
        self.assertEqual(self.suggested(self.crew), [])

    def test_a_source_inside_the_short_subtree_is_never_used(self):
        station = self.location("Synthetic station")
        bay = self.child("Synthetic bay", station)
        self.receive(bay, 6)
        self.receive(self.cabinet, 3)
        self.put(scope="SUBTREE", location_id=station, minimum=10, target=10)
        self.put(location_id=bay, target=2)
        self.put(location_id=self.cabinet, target=1)
        self.assertEqual(
            self.suggested(),
            [
                ("TRANSFER", self.cabinet, station, None, 2),
                ("PURCHASE", None, station, None, 2),
            ],
        )

    def test_a_parent_shortfall_is_split_across_variants_in_order(self):
        first = self.add_variant(self.item_id, "GLV-1-A", {"Size": "A"})
        second = self.add_variant(self.item_id, "GLV-1-B", {"Size": "B"})
        self.receive(self.cabinet, 3, variant_id=first)
        self.receive(self.cabinet, 6, variant_id=second)
        self.put(minimum=5, target=8)
        self.put(location_id=self.cabinet, target=2)
        self.assertEqual(
            self.suggested(),
            [
                ("TRANSFER", self.cabinet, self.shelf, first, 3),
                ("TRANSFER", self.cabinet, self.shelf, second, 4),
                ("PURCHASE", None, self.shelf, None, 1),
            ],
        )

    def test_parent_and_variant_shortfalls_add_up_without_offering_stock_twice(self):
        first = self.add_variant(self.item_id, "GLV-1-A", {"Size": "A"})
        second = self.add_variant(self.item_id, "GLV-1-B", {"Size": "B"})
        self.receive(self.shelf, 1, variant_id=second)
        self.receive(self.cabinet, 3, variant_id=first)
        self.receive(self.cabinet, 10, variant_id=second)
        self.put(variant_id=first, minimum=2, target=4)
        self.put(minimum=5, target=6)
        self.put(location_id=self.cabinet, minimum=None, target=0)
        self.put(location_id=self.cabinet, variant_id=first, target=1)
        rows = self.suggested()
        self.assertEqual(
            rows,
            [
                ("TRANSFER", self.cabinet, self.shelf, first, 2),
                ("PURCHASE", None, self.shelf, first, 2),
                ("TRANSFER", self.cabinet, self.shelf, second, 1),
            ],
        )
        # The rows meet the parent's need (6 - 1 usable) exactly; the source keeps its variant
        # target of 1.
        self.assertEqual(sum(row[-1] for row in rows), 5)
        self.assertEqual(
            sum(row[-1] for row in rows if row[0] == "TRANSFER" and row[3] == first), 2
        )

    def test_a_subtree_met_by_a_direct_suggestion_inside_it_gets_no_rows(self):
        station = self.location("Synthetic station")
        bay = self.child("Synthetic bay", station)
        self.put(scope="SUBTREE", location_id=station, minimum=5, target=5)
        self.put(location_id=bay, minimum=5, target=5)
        self.assertEqual(self.suggested(), [("PURCHASE", None, bay, None, 5)])

    def test_a_source_never_goes_below_its_parent_target(self):
        first = self.add_variant(self.item_id, "GLV-1-A", {"Size": "A"})
        self.receive(self.cabinet, 10, variant_id=first)
        self.put(variant_id=first, minimum=5, target=5)
        self.put(location_id=self.cabinet, variant_id=first, minimum=None, target=0)
        self.put(location_id=self.cabinet, target=8)
        self.assertEqual(
            self.suggested(),
            [
                ("TRANSFER", self.cabinet, self.shelf, first, 2),
                ("PURCHASE", None, self.shelf, first, 3),
            ],
        )

    def test_suggestions_write_nothing(self):
        self.receive(self.cabinet, 10)
        self.put(minimum=5, target=10)
        self.put(location_id=self.cabinet, target=6)
        before = (StockThresholdEvent.objects.count(), AuditEvent.objects.count())
        self.suggested()
        self.assertEqual((StockThresholdEvent.objects.count(), AuditEvent.objects.count()), before)


class ThresholdDatabaseTests(ThresholdCase):
    def raw_identity(self, scope, location_id, variant_id=None):
        """A synthetic running SET receipt that names a new threshold, then the identity written
        raw: the trigger is satisfied, so only the unique key can refuse it."""
        threshold_id = new_id()
        receipt = append_receipt(
            organization=self.org,
            operation_id=new_id(),
            actor_user=self.admin,
            command_type="STOCK_THRESHOLD_SET",
            request_digest="0" * 64,
            response_status=200,
            response_body={"threshold_id": threshold_id},
            correlation_id=new_id(),
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO stock_threshold (id, organization_id, scope, location_id, item_id, "
                "variant_id, command_id, actor_user_id, actor_roles_at_time, "
                "actor_custom_roles_at_time, recorded_at) "
                "SELECT %s, r.organization_id, %s, %s, %s, %s, r.id, r.actor_user_id, '[]', "
                "'[]', r.recorded_at FROM command_receipt r WHERE r.id=%s",
                [threshold_id, scope, location_id, self.item_id, variant_id, str(receipt.pk)],
            )
        return threshold_id

    def test_the_unique_key_refuses_a_duplicate_agency_threshold(self):
        self.put(scope="AGENCY")
        with (
            self.assertRaisesRegex(DatabaseError, "Duplicate entry"),
            transaction.atomic(),
        ):
            self.raw_identity("AGENCY", None)
        self.assertEqual(StockThreshold.objects.count(), 1)

    def test_the_unique_key_refuses_a_duplicate_parent_threshold(self):
        self.put(scope="SUBTREE", location_id=self.shelf)
        with (
            self.assertRaisesRegex(DatabaseError, "Duplicate entry"),
            transaction.atomic(),
        ):
            self.raw_identity("SUBTREE", self.shelf)
        # A variant threshold at the same place is another key.
        variant = self.add_variant(self.item_id, "GLV-1-S", {"Size": "S"})
        with transaction.atomic():
            self.raw_identity("SUBTREE", self.shelf, variant)
        self.assertEqual(StockThreshold.objects.count(), 2)

    def test_raw_writes_and_changes_are_refused(self):
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a threshold is created by its command"),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "INSERT INTO stock_threshold (id, organization_id, scope, location_id, item_id, "
                "variant_id, command_id, actor_user_id, actor_roles_at_time, "
                "actor_custom_roles_at_time, recorded_at) "
                "SELECT %s, r.organization_id, 'AGENCY', NULL, %s, NULL, r.id, r.actor_user_id, "
                "'[]', '[]', r.recorded_at FROM command_receipt r LIMIT 1",
                [str(uuid4()), self.item_id],
            )
        threshold_id = self.put(scope="AGENCY", minimum=2)["threshold_id"]
        event = StockThresholdEvent.objects.get(threshold_id=threshold_id)
        # The completed SET's receipt is not reused for another event.
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a threshold event needs a running command"),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "INSERT INTO stock_threshold_event (id, organization_id, threshold_id, "
                "command_id, actor_user_id, actor_roles_at_time, actor_custom_roles_at_time, "
                "sequence, event_type, minimum, target, maximum, reason, snapshot, recorded_at) "
                "SELECT %s, r.organization_id, %s, r.id, r.actor_user_id, '[]', '[]', 2, 'SET', "
                "9, NULL, NULL, 'Synthetic raw', '{}', r.recorded_at "
                "FROM command_receipt r WHERE r.id=%s",
                [str(uuid4()), threshold_id, str(event.command_id)],
            )
        with transaction.atomic(), self.assertRaisesRegex(DatabaseError, "append-only table"):
            StockThresholdEvent.objects.filter(pk=event.pk).update(minimum=99)
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "append-only table"),
            connection.cursor() as cursor,
        ):
            cursor.execute("DELETE FROM stock_threshold WHERE id=%s", [threshold_id])

    def test_the_database_refuses_unordered_levels_from_a_command(self):
        with (
            mock.patch.object(thresholds, "levels", return_value=(5, 3, None)),
            self.assertRaises(Exception) as raised,
        ):
            self.put(scope="AGENCY")
        chain, error = [], raised.exception
        while error is not None and len(chain) < 10:
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertTrue(any("stock_threshold_evt_levels_order" in text for text in chain), chain)
        self.assertFalse(StockThreshold.objects.exists())


class ThresholdPageTests(ThresholdCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post("/inventory/thresholds/", data or {})
        else:
            request = factory.get("/inventory/thresholds/", data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_threshold_pages_need_access_and_show_status_and_history(self):
        self.receive(self.shelf, 2)
        threshold_id = self.put(minimum=5, target=10, reason="Synthetic par")["threshold_id"]
        self.assertEqual(self.call(threshold_list, self.supervisor).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_THRESHOLDS", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.assertEqual(self.call(threshold_new, self.supervisor).status_code, 403)
        self.assertEqual(self.call(replenishment, self.supervisor).status_code, 403)
        link = reverse("inventory-threshold", args=[threshold_id])
        response = self.call(threshold_list, self.admin)
        self.assertContains(response, link)
        self.assertContains(response, "<td>Below minimum</td>", html=False)
        response = self.call(threshold_list, self.admin, data={"status": "WITHIN"})
        self.assertNotContains(response, link)
        response = self.call(threshold_detail, self.admin, threshold_id=threshold_id)
        self.assertContains(response, "Synthetic par")
        self.assertContains(response, "Clear this threshold")
        self.assertEqual(self.call(threshold_new, self.admin).status_code, 200)
        # IAZ-5: a threshold the user may not view is absent.
        self.allow("view_stock", self.cabinet)
        from django.http import Http404

        with self.assertRaises(Http404):
            self.call(threshold_detail, self.supervisor, threshold_id=threshold_id)

    def test_an_ambiguous_item_filter_stays_applied_and_visible(self):
        duplicate = self.create_item(internal_id="GLV-2")
        first = self.put(item_id=self.item_id)["threshold_id"]
        second = self.put(item_id=duplicate)["threshold_id"]

        response = self.call(threshold_list, self.admin, data={"item": self.item_id})

        self.assertContains(response, reverse("inventory-threshold", args=[first]))
        self.assertNotContains(response, reverse("inventory-threshold", args=[second]))
        self.assertContains(response, "current filter; ambiguous label")

    def test_set_and_clear_from_the_pages(self):
        response = self.call(
            threshold_new,
            self.admin,
            method="post",
            data={
                "operation_id": str(uuid4()),
                "scope": "DIRECT",
                "location_id": self.shelf,
                "item_id": self.item_id,
                "minimum": "3",
                "target": "",
                "maximum": "9",
            },
        )
        self.assertEqual(response.status_code, 302)
        threshold = StockThreshold.objects.get()
        response = self.call(
            threshold_detail,
            self.admin,
            method="post",
            threshold_id=str(threshold.pk),
            data={
                "operation_id": str(uuid4()),
                "action": "set",
                "revision": "1",
                "minimum": "9",
                "maximum": "3",
            },
        )
        self.assertEqual(response.status_code, 409)
        response = self.call(
            threshold_detail,
            self.admin,
            method="post",
            threshold_id=str(threshold.pk),
            data={"operation_id": str(uuid4()), "action": "clear", "revision": "1"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(threshold.events.order_by("sequence").values_list("event_type", flat=True)),
            ["SET", "CLEARED"],
        )
        response = self.call(
            threshold_new,
            self.admin,
            method="post",
            data={"operation_id": str(uuid4()), "scope": "DIRECT", "minimum": "x"},
        )
        self.assertEqual(response.status_code, 400)

    def test_replenishment_links_to_a_prefilled_transfer(self):
        self.receive(self.shelf, 2)
        self.receive(self.cabinet, 10)
        self.put(minimum=5, target=10)
        self.put(location_id=self.cabinet, target=6)
        response = self.call(replenishment, self.admin)
        self.assertContains(response, "Transfer")
        self.assertContains(response, "Buy")
        self.assertContains(response, f"source={self.cabinet}")
        response = self.call(
            transfer_new,
            self.admin,
            data={
                "source": self.cabinet,
                "destination": self.shelf,
                "target": self.item_id,
                "quantity": "4",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, 'name="line-0-quantity" inputmode="numeric" size="6" value="4"'
        )
        self.assertFalse(InventoryTransfer.objects.exists())

    def test_the_stock_page_shows_the_direct_threshold_status(self):
        self.receive(self.shelf, 2)
        self.put(minimum=5, target=10)
        response = self.call(stock_list, self.admin)
        self.assertContains(response, "Threshold here")
        self.assertContains(response, "Whole item: Below minimum")
