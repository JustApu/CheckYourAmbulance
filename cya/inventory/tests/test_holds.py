"""Stock holds, usability and disposal (SPEC 10.8 MOV-12, issue #595)."""

import datetime
import importlib
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory
from django.utils import timezone

from cya.core import audit_commands
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import disposition_reasons, dispositions, holds, ledger, stock
from cya.inventory.commands import create_location
from cya.inventory.grants import set_inventory_grant
from cya.inventory.hold_views import hold_detail, hold_list, hold_new
from cya.inventory.models import (
    InventoryDispositionReason,
    LedgerTransaction,
    StockBalance,
    StockHold,
    StockHoldEvent,
)
from cya.inventory.tests.test_allocation import AllocationCase
from cya.inventory.tests.test_ledger import LATER
from cya.routing.modules import INVENTORY, test_agency_modules


class HoldCase(AllocationCase):
    def place(self, **overrides):
        values = {
            "target_kind": "ITEM",
            "scope": "AGENCY",
            "item_id": self.item_id,
            "reason": "Synthetic hold",
        }
        values.update(overrides)
        return self.invoke(holds.place_hold, **values)

    def hold(self, hold_id):
        return StockHold.objects.get(pk=hold_id)

    def balances(self, lot=None, expiry=None):
        rows = StockBalance.objects.filter(organization=self.org, item_id=self.item_id)
        if lot is not None:
            rows = rows.filter(lot=lot)
        if expiry is not None:
            rows = rows.filter(expiry=datetime.date.fromisoformat(expiry))
        return list(rows.order_by("location_id"))


class HoldCommandTests(HoldCase):
    def test_an_item_hold_covers_current_and_future_stock_until_release(self):
        self.post("RECEIPT", [self.line(self.shelf, 5), self.line(self.cabinet, 5)])
        placed = self.place(scope="AGENCY", reason="Synthetic recall").body
        hold_id = placed["hold_ids"][0]
        self.assertEqual(placed["target_kind"], "ITEM")
        self.assertEqual(self.hold(hold_id).target_kind, "ITEM")
        groups, _more = stock.stock_groups(self.admin, item_id=self.item_id)
        self.assertTrue(groups)
        self.assertTrue(all(stock.HELD in group.reasons for group in groups))
        self.assertEqual(stock.usable_quantity(self.org, item_id=self.item_id), 0)
        self.assertEqual(self.suggest(1).lines, ())
        self.assertEqual(
            AuditEvent.objects.get(command__command_type="STOCK_HOLD_PLACE").target_type,
            "STOCK_HOLD",
        )

        self.post("RECEIPT", [self.line(self.shelf, 3, lot="L2")])
        self.assertEqual(stock.usable_quantity(self.org, item_id=self.item_id), 0)
        self.invoke(holds.release_hold, hold_id=hold_id)
        self.assertEqual(stock.usable_quantity(self.org, item_id=self.item_id), 13)
        self.assertTrue(
            StockHoldEvent.objects.filter(hold_id=hold_id, event_type="RELEASED").exists()
        )
        self.assertEqual(
            stock.unusable_reasons(
                expiry=None, location_kind="ORDINARY", today=self.today(), held=False
            ),
            (),
        )

    def test_a_lot_hold_is_exact_and_location_scope_covers_only_its_subtree(self):
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 4, lot="A"),
                self.line(self.shelf, 4, lot="B"),
                self.line(self.cabinet, 4, lot="A"),
            ],
        )
        self.place(
            target_kind="LOT",
            scope="LOCATION",
            location_id=self.shelf,
            lot="A",
        )
        shelf_a = self.group(lot="A")
        shelf_b = self.group(lot="B")
        cabinet_a = self.group(location_id=self.cabinet, lot="A")
        held = holds.held_quantities([shelf_a, shelf_b, cabinet_a])
        self.assertEqual(held[str(shelf_a.pk)], 4)
        self.assertEqual(held[str(shelf_b.pk)], 0)
        self.assertEqual(held[str(cabinet_a.pk)], 0)

    def test_a_quantity_hold_allocates_fefo_and_releases_by_group(self):
        self.post(
            "RECEIPT",
            [
                self.line(self.shelf, 5, lot="A", expiry="2030-01-31"),
                self.line(self.shelf, 5, lot="B", expiry="2031-01-31"),
            ],
        )
        placed = self.place(
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=self.shelf,
            quantity=7,
        ).body
        rows = list(StockHold.objects.filter(batch_id=placed["hold_batch_id"]).order_by("lot"))
        self.assertEqual([(row.lot, row.quantity) for row in rows], [("A", 5), ("B", 2)])
        groups = {row.lot: row for row in self.balances()}
        held = holds.held_quantities(groups.values())
        self.assertEqual(held[str(groups["A"].pk)], 5)
        self.assertEqual(held[str(groups["B"].pk)], 2)
        available = holds.available_quantities(groups.values())
        self.assertEqual(available[str(groups["A"].pk)], 0)
        self.assertEqual(available[str(groups["B"].pk)], 3)
        suggestion = self.suggest(10)
        self.assertEqual([(line.lot, line.quantity) for line in suggestion.lines], [("B", 3)])
        self.assertEqual(suggestion.shortfall, 7)

        self.invoke(holds.release_hold, hold_id=str(rows[1].pk))
        available = holds.available_quantities(groups.values())
        self.assertEqual(available[str(groups["A"].pk)], 0)
        self.assertEqual(available[str(groups["B"].pk)], 5)

    def test_quantity_holds_never_overlap_and_need_view_stock(self):
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.place(target_kind="QUANTITY", scope="LOCATION", location_id=self.shelf, quantity=6)
        with self.assertRaises(CommandRefused) as raised:
            self.place(
                target_kind="QUANTITY",
                scope="LOCATION",
                location_id=self.shelf,
                quantity=6,
            )
        self.assertEqual(raised.exception.reason_code, "INSUFFICIENT_STOCK")

        self.allow("adjust", self.shelf)
        with self.assertRaises(CommandDenied):
            self.invoke(
                holds.place_hold,
                actor=self.supervisor,
                target_kind="QUANTITY",
                scope="LOCATION",
                location_id=self.shelf,
                item_id=self.item_id,
                quantity=1,
                reason="Synthetic hold",
            )
        self.allow("view_stock", self.shelf)
        placed = self.invoke(
            holds.place_hold,
            actor=self.supervisor,
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=self.shelf,
            item_id=self.item_id,
            quantity=1,
            reason="Synthetic hold",
        )
        self.assertEqual(len(placed.body["hold_ids"]), 1)

    def test_agency_scope_needs_root_adjust(self):
        self.allow("adjust", self.shelf)
        self.allow("view_stock", self.shelf)
        with self.assertRaises(CommandDenied):
            self.invoke(
                holds.place_hold,
                actor=self.supervisor,
                target_kind="ITEM",
                scope="AGENCY",
                item_id=self.item_id,
                reason="Synthetic hold",
            )
        placed = self.invoke(
            holds.place_hold,
            actor=self.supervisor,
            target_kind="ITEM",
            scope="LOCATION",
            location_id=self.shelf,
            item_id=self.item_id,
            reason="Synthetic hold",
        )
        self.assertEqual(placed.body["scope"], "LOCATION")

    def test_denied_place_and_release_audit_name_the_actor(self):
        with self.assertRaises(CommandDenied):
            self.invoke(
                holds.place_hold,
                actor=self.supervisor,
                target_kind="ITEM",
                scope="AGENCY",
                item_id=self.item_id,
                reason="Synthetic hold",
            )
        placed = self.place(scope="AGENCY").body
        with self.assertRaises(CommandDenied):
            self.invoke(
                holds.release_hold,
                actor=self.supervisor,
                hold_id=placed["hold_ids"][0],
            )
        for action in ("STOCK_HOLD_PLACE", "STOCK_HOLD_RELEASE"):
            with self.subTest(action=action):
                event = AuditEvent.objects.get(action=action, outcome="DENIED")
                self.assertEqual(event.actor_user, self.supervisor)

    def test_denied_quantity_placement_audits_the_actor(self):
        self.allow("adjust", self.shelf)
        with self.assertRaises(CommandDenied):
            self.invoke(
                holds.place_hold,
                actor=self.supervisor,
                target_kind="QUANTITY",
                scope="LOCATION",
                location_id=self.shelf,
                item_id=self.item_id,
                quantity=1,
                reason="Synthetic hold",
            )
        event = AuditEvent.objects.get(action="STOCK_HOLD_PLACE", outcome="DENIED")
        self.assertEqual(event.actor_user, self.supervisor)

    def test_invalid_hold_targets_and_quantities_are_refused(self):
        cases = (
            ({"reason": ""}, "HOLD_REASON_REQUIRED"),
            ({"target_kind": "UNKNOWN"}, "INVALID_HOLD_TARGET"),
            ({"item_id": str(uuid4())}, "CATALOG_ITEM_NOT_FOUND"),
            ({"target_kind": "QUANTITY", "quantity": None}, "INVALID_QUANTITY"),
            ({"target_kind": "ITEM", "quantity": 1}, "INVALID_HOLD_TARGET"),  # 7802094334
            ({"target_kind": "ITEM", "quantity": "2"}, "INVALID_HOLD_TARGET"),
            ({"target_kind": "QUANTITY", "quantity": 1000}, "INSUFFICIENT_STOCK"),
        )
        for overrides, reason in cases:
            with self.subTest(reason=reason):
                values = {
                    "target_kind": "ITEM",
                    "scope": "AGENCY",
                    "item_id": self.item_id,
                    "reason": "Synthetic hold",
                }
                values.update(overrides)
                with self.assertRaises(CommandRefused) as raised:
                    self.invoke(holds.place_hold, **values)
                self.assertEqual(raised.exception.reason_code, reason)

        item = self.create_item(internal_id="HOLD-ASSET", tracking_mode="INDIVIDUAL")
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(
                holds.place_hold,
                target_kind="ITEM",
                scope="AGENCY",
                item_id=item,
                reason="Synthetic hold",
            )
        self.assertEqual(raised.exception.reason_code, "ITEM_IS_ASSET")

    def test_the_ledger_rechecks_holds_for_withdrawal_and_transfer(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        self.place(scope="LOCATION", location_id=self.shelf)
        line = {
            "item_id": self.item_id,
            "location_id": self.shelf,
            "quantity": 1,
            "lot": "L1",
            "expiry": LATER,
        }
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(
                ledger.post_transaction,
                transaction_type="WITHDRAWAL",
                lines=[line],
                destination="OTHER",
                destination_text="Synthetic recall check",
            )
        self.assertEqual(raised.exception.reason_code, "STOCK_HELD")
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(
                ledger.post_transaction,
                transaction_type="TRANSFER",
                lines=[{**line, "destination_location_id": self.cabinet}],
            )
        self.assertEqual(raised.exception.reason_code, "STOCK_HELD")

    def test_a_direct_disposition_consumes_quantity_holds(self):
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        placed = self.place(
            target_kind="QUANTITY",
            scope="LOCATION",
            location_id=self.shelf,
            quantity=3,
        ).body
        hold_id = placed["hold_ids"][0]
        self.invoke(
            ledger.post_transaction,
            transaction_type="DISPOSITION",
            lines=[
                {
                    "item_id": self.item_id,
                    "location_id": self.shelf,
                    "quantity": 2,
                    "lot": "L1",
                    "expiry": LATER,
                }
            ],
            reason="Synthetic disposal",
        )
        event = StockHoldEvent.objects.get(hold_id=hold_id, event_type="DISPOSED")
        self.assertEqual(event.quantity, 2)
        self.assertEqual(holds.hold_states([self.hold(hold_id)])[0].outstanding, 1)

    def test_a_disposition_of_an_item_hold_keeps_the_hold_for_future_stock(self):
        disposition_reasons.ensure_default_disposition_reasons(self.org.pk)
        reason = InventoryDispositionReason.objects.get(organization=self.org, seed_key="DAMAGED")
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        placed = self.place(scope="LOCATION", location_id=self.shelf).body
        hold_id = placed["hold_ids"][0]
        group = self.group()
        draft = self.invoke(
            dispositions.create_disposition,
            header={"reason_id": str(reason.pk), "supplier_id": None, "notes": ""},
            lines=[
                {
                    "item_id": self.item_id,
                    "location_id": self.shelf,
                    "quantity": 5,
                    "picks": [{"balance_id": str(group.pk), "quantity": 5}],
                }
            ],
        ).body["disposition_id"]
        self.invoke(
            dispositions.post_disposition,
            disposition_id=draft,
            revision=1,
        )
        self.assertEqual(self.balance(self.shelf), 0)
        self.assertTrue(holds.hold_states([self.hold(hold_id)])[0].active)
        self.assertFalse(
            StockHoldEvent.objects.filter(hold_id=hold_id, event_type="RELEASED").exists()
        )

    def test_a_quantity_hold_above_the_32_bit_range_is_kept_and_released(self):  # 7798072224
        big = 2**32 + 1
        box = self.add_unit(self.item_id, "pallet", 1_000_000)
        self.post("RECEIPT", [self.line(self.shelf, 5_000, unit_conversion_id=box)])
        placed = self.place(
            target_kind="QUANTITY", scope="LOCATION", location_id=self.shelf, quantity=big
        ).body
        hold_id = placed["hold_ids"][0]
        self.assertEqual(self.hold(hold_id).quantity, big)
        self.assertEqual(
            StockHoldEvent.objects.get(hold_id=hold_id, event_type="PLACED").quantity, big
        )
        self.invoke(holds.release_hold, hold_id=hold_id)
        state = holds.hold_states([self.hold(hold_id)])[0]
        self.assertFalse(state.active)
        self.assertEqual(
            StockHoldEvent.objects.get(hold_id=hold_id, event_type="RELEASED").quantity, big
        )

    def test_quantity_placement_skips_a_descendant_the_actor_may_not_view(self):  # 7797874615
        bin_id = self.invoke(
            create_location, name="Synthetic denied bin", parent_id=self.shelf
        ).body["location_id"]
        self.post("RECEIPT", [self.line(self.shelf, 5), self.line(bin_id, 5)])
        self.allow("adjust", self.shelf)
        self.allow("view_stock", self.shelf)
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="view_stock",
                location_id=bin_id,
                effect="DENY",
                **self.context(self.admin),
            )

        def place(quantity):
            return self.invoke(
                holds.place_hold,
                actor=self.supervisor,
                target_kind="QUANTITY",
                scope="LOCATION",
                location_id=self.shelf,
                item_id=self.item_id,
                quantity=quantity,
                reason="Synthetic hold",
            )

        with self.assertRaises(CommandRefused) as raised:
            place(6)
        self.assertEqual(raised.exception.reason_code, "INSUFFICIENT_STOCK")
        placed = place(5).body
        held = StockHold.objects.filter(pk__in=placed["hold_ids"])
        self.assertEqual({str(h.balance.location_id) for h in held}, {str(self.shelf)})

    def test_a_posted_disposition_consumes_quantity_holds_and_audits_them(self):  # 7798038440
        disposition_reasons.ensure_default_disposition_reasons(self.org.pk)
        reason = InventoryDispositionReason.objects.get(organization=self.org, seed_key="DAMAGED")
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        hold_id = self.place(
            target_kind="QUANTITY", scope="LOCATION", location_id=self.shelf, quantity=3
        ).body["hold_ids"][0]
        group = self.group()
        draft = self.invoke(
            dispositions.create_disposition,
            header={"reason_id": str(reason.pk), "supplier_id": None, "notes": ""},
            lines=[
                {
                    "item_id": self.item_id,
                    "location_id": self.shelf,
                    "quantity": 2,
                    "picks": [{"balance_id": str(group.pk), "quantity": 2}],
                }
            ],
        ).body["disposition_id"]
        self.invoke(dispositions.post_disposition, disposition_id=draft, revision=1)
        event = StockHoldEvent.objects.get(hold_id=hold_id, event_type="DISPOSED")
        self.assertEqual(event.quantity, 2)
        self.assertEqual(holds.hold_states([self.hold(hold_id)])[0].outstanding, 1)
        posted = AuditEvent.objects.filter(
            target_type="INVENTORY_DISPOSITION", target_id=draft, command_id=event.command_id
        ).get()
        self.assertEqual(
            posted.new_snapshot["values"]["holds_disposed"],
            [{"hold_id": hold_id, "balance_id": str(group.pk), "quantity": 2}],
        )

    def test_a_disposed_event_needs_its_own_disposition(self):  # 7797888169
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        hold_id = self.place(
            target_kind="QUANTITY", scope="LOCATION", location_id=self.shelf, quantity=3
        ).body["hold_ids"][0]
        hold = self.hold(hold_id)

        def raw_disposed(command_id, quantity):
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO stock_hold_event (id, organization_id, hold_id, command_id, "
                    "actor_user_id, actor_roles_at_time, actor_custom_roles_at_time, sequence, "
                    "event_type, quantity, reason, snapshot, recorded_at) "
                    "SELECT %s, r.organization_id, %s, r.id, r.actor_user_id, '[]', '[]', "
                    "(SELECT MAX(e.sequence)+1 FROM stock_hold_event e WHERE e.hold_id=%s), "
                    "'DISPOSED', %s, 'Synthetic raw', '{}', r.recorded_at "
                    "FROM command_receipt r WHERE r.id=%s",
                    [str(uuid4()), hold_id, hold_id, quantity, str(command_id)],
                )

        # The placement's own completed receipt is not a running disposition.
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a hold disposal needs a running disposition"),
        ):
            raw_disposed(hold.command_id, 1)
        # A real disposition's receipt cannot be reused beyond what it removed from the group.
        self.invoke(
            ledger.post_transaction,
            transaction_type="DISPOSITION",
            lines=[
                {
                    "item_id": self.item_id,
                    "location_id": self.shelf,
                    "quantity": 1,
                    "lot": "L1",
                    "expiry": LATER,
                }
            ],
            reason="Synthetic disposal",
        )
        disposed = StockHoldEvent.objects.get(hold_id=hold_id, event_type="DISPOSED")
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a hold disposal needs a running disposition"),
        ):
            raw_disposed(disposed.command_id, 1)
        self.assertEqual(holds.hold_states([self.hold(hold_id)])[0].outstanding, 2)

    def test_a_completed_disposition_is_not_reused_for_a_hold_at_the_same_instant(
        self,
    ):  # 7801885349
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        instant = timezone.now().replace(microsecond=0)
        real = audit_commands.append_receipt

        def pinned(**kwargs):
            return real(**{**kwargs, "recorded_at": instant})

        with mock.patch.object(audit_commands, "append_receipt", side_effect=pinned):
            self.invoke(
                ledger.post_transaction,
                transaction_type="DISPOSITION",
                lines=[
                    {
                        "item_id": self.item_id,
                        "location_id": self.shelf,
                        "quantity": 1,
                        "lot": "L1",
                        "expiry": LATER,
                    }
                ],
                reason="Synthetic disposal",
            )
            hold_id = self.place(
                target_kind="QUANTITY", scope="LOCATION", location_id=self.shelf, quantity=1
            ).body["hold_ids"][0]
        hold = self.hold(hold_id)
        disposal = LedgerTransaction.objects.get(
            organization_id=self.org.pk, transaction_type="DISPOSITION"
        )
        self.assertEqual(hold.recorded_at, disposal.recorded_at)
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a hold disposal needs a running disposition"),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "INSERT INTO stock_hold_event (id, organization_id, hold_id, command_id, "
                "actor_user_id, actor_roles_at_time, actor_custom_roles_at_time, sequence, "
                "event_type, quantity, reason, snapshot, recorded_at) "
                "SELECT %s, r.organization_id, %s, r.id, r.actor_user_id, '[]', '[]', 2, "
                "'DISPOSED', 1, 'Synthetic raw', '{}', r.recorded_at "
                "FROM command_receipt r WHERE r.id=%s",
                [str(uuid4()), hold_id, str(disposal.command_id)],
            )
        self.assertEqual(holds.hold_states([self.hold(hold_id)])[0].outstanding, 1)

    def test_a_running_disposition_cannot_dispose_more_than_it_removed(self):  # 7797888169
        self.post("RECEIPT", [self.line(self.shelf, 5)])
        hold_id = self.place(
            target_kind="QUANTITY", scope="LOCATION", location_id=self.shelf, quantity=3
        ).body["hold_ids"][0]
        real = holds.consume_disposed

        def over(receipt, current, ledger_lines, disposition_id):
            consumed = real(receipt, current, ledger_lines, disposition_id)
            holds._append_event(
                receipt, current, self.hold(hold_id), "DISPOSED", quantity=1, reason="Extra"
            )
            return consumed

        with (
            mock.patch.object(holds, "consume_disposed", side_effect=over),
            self.assertRaises(Exception) as raised,
        ):
            self.invoke(
                ledger.post_transaction,
                transaction_type="DISPOSITION",
                lines=[
                    {
                        "item_id": self.item_id,
                        "location_id": self.shelf,
                        "quantity": 1,
                        "lot": "L1",
                        "expiry": LATER,
                    }
                ],
                reason="Synthetic disposal",
            )
        chain, error = [], raised.exception
        while error is not None and len(chain) < 10:
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertTrue(
            any("a hold disposal exceeds its disposed stock" in text for text in chain), chain
        )
        self.assertEqual(holds.hold_states([self.hold(hold_id)])[0].outstanding, 3)

    def test_raw_hold_writes_and_updates_are_refused(self):
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a hold is placed by its command"),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "INSERT INTO stock_hold "
                "(id, organization_id, batch_id, scope, location_id, target_kind, item_id, "
                "variant_id, lot, expiry, quantity, balance_id, reason, command_id, "
                "actor_user_id, actor_roles_at_time, actor_custom_roles_at_time, recorded_at) "
                "VALUES (%s, %s, %s, 'AGENCY', NULL, 'ITEM', %s, NULL, '', NULL, NULL, NULL, "
                "'Synthetic raw', %s, %s, '[]', '[]', %s)",
                [
                    str(uuid4()),
                    str(self.org.pk),
                    str(uuid4()),
                    str(self.item_id),
                    str(uuid4()),
                    str(self.admin.pk),
                    timezone.now(),
                ],
            )
        placed = self.place(scope="AGENCY").body
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "append-only table"),
        ):
            StockHold.objects.filter(pk=placed["hold_ids"][0]).update(reason="changed")

    def test_the_reverse_drops_every_check_and_trigger_it_creates(self):  # issue #703
        rules = importlib.import_module("cya.inventory.migrations.0053_stock_hold_rules")
        hold_sql = [s for s in rules.SQL if s not in rules.AUDIT_SQL]
        created = [s.split("`")[1] for s in hold_sql if s.startswith("CREATE TRIGGER")]
        checks = [s.split("`")[3] for s in hold_sql if " CHECK " in s]
        self.assertEqual(len(created), 6)
        self.assertEqual(len(checks), 8)
        drops = [
            s for s in rules.REVERSE_SQL if s.startswith(("DROP TRIGGER", "ALTER TABLE `stock"))
        ]
        for name in created + checks:
            with self.subTest(name):
                self.assertTrue(any(f"`{name}`" in s for s in drops))
        # The audit guard is restored by AUDIT_REVERSE_SQL and never dropped afterwards.
        audit_triggers = [
            s.split()[2].strip("`") for s in rules.AUDIT_SQL if s.startswith("CREATE TRIGGER")
        ]
        self.assertTrue(audit_triggers)
        for name in audit_triggers:
            last = max(index for index, s in enumerate(rules.REVERSE_SQL) if name in s)
            self.assertTrue(rules.REVERSE_SQL[last].lstrip().startswith("CREATE TRIGGER"))

    def test_reverse_guard_refuses_while_hold_history_exists(self):
        rules = importlib.import_module("cya.inventory.migrations.0053_stock_hold_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_hold_rows(live_apps, editor)
        self.place(scope="AGENCY")
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_hold_rows(live_apps, editor)


class HoldPageTests(HoldCase):
    def call(self, view, user, method="get", data=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post("/inventory/holds/", data or {})
        else:
            request = factory.get("/inventory/holds/", data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_hold_pages_require_access_and_show_history(self):
        self.post("RECEIPT", [self.line(self.shelf, 3)])
        placed = self.place(scope="LOCATION", location_id=self.shelf).body
        hold_id = placed["hold_ids"][0]
        self.assertEqual(self.call(hold_list, self.supervisor).status_code, 403)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="VIEW_INVENTORY_HOLDS",
                outcome="DENIED",
                actor_user=self.supervisor,
            ).exists()
        )
        response = self.call(hold_list, self.admin)
        self.assertContains(response, "Stock holds")
        response = self.call(hold_detail, self.admin, hold_id=hold_id)
        self.assertContains(response, "Synthetic hold")
        self.assertContains(response, "placed")
        self.assertEqual(self.call(hold_new, self.admin).status_code, 200)
