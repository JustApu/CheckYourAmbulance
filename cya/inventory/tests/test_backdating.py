"""The agency backdating window and its rule for every posting (SPEC 10.9 LCR-3, LCR-4, OQ-99,
AC-51(2); issue #597)."""

import datetime
import importlib
import io
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from django.apps import apps as live_apps
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, SimpleTestCase
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.authorization.custom_roles import (
    assign_custom_role,
    create_custom_role,
    rename_custom_role,
)
from cya.authorization.inventory_bootstrap import bootstrap_inventory_access
from cya.authorization.roles import grant_initial_crew
from cya.authorization.views import ROLE_LABELS
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import backdating, costs, thresholds
from cya.inventory.backdating_views import backdating_window
from cya.inventory.models import (
    InventoryBackdatingWindow,
    LedgerLine,
    LedgerTransaction,
    PropertyAssignment,
    PropertyAssignmentEvent,
)
from cya.inventory.tests.test_corrections import CorrectionCase, CorrectionPageTests
from cya.routing.modules import INVENTORY, test_agency_modules

WHY = "Synthetic paper record entered late"
# The apps whose records a backdated posting must never create (LCR-4).
OUTSIDE_APPS = (
    "cya_checks",
    "cya_deficiencies",
    "cya_inspections",
    "cya_kits",
    "cya_notifications",
    "cya_obligations",
    "cya_paper",
    "cya_seals",
)


class BackdatingRuleTests(SimpleTestCase):
    def test_the_edge_of_the_window_is_within_it(self):
        recorded = datetime.datetime(2026, 3, 8, 12, 0, tzinfo=datetime.UTC)
        tick = datetime.timedelta(microseconds=1)
        day = datetime.timedelta(hours=24)
        self.assertFalse(backdating.beyond(None, recorded, 0))
        self.assertFalse(backdating.beyond(recorded, recorded, 0))
        self.assertTrue(backdating.beyond(recorded - tick, recorded, 0))
        self.assertFalse(backdating.beyond(recorded - day, recorded, 24))
        self.assertTrue(backdating.beyond(recorded - day - tick, recorded, 24))
        # A later instant is never beyond the window; the posting refuses it as in the future.
        self.assertFalse(backdating.beyond(recorded + day, recorded, 0))


class BackdatingCase(CorrectionCase):
    def set_window(self, hours, revision=None, actor=None):
        if revision is None:
            revision = backdating.current_window(self.org.pk)
            revision = 0 if revision is None else revision.revision
        return self.invoke(backdating.set_window, actor, window_hours=hours, revision=revision).body

    def ago(self, **delta):
        return timezone.now() - datetime.timedelta(**delta)

    def stepped_back_windows(self):
        """A 24-hour window set three hours ago and a window of 0 set now: an instant between them
        is under the 24-hour window, though the newest revision is 0."""
        with clock_at(self.ago(hours=3)):
            self.set_window(24)
        self.set_window(0)
        between = self.ago(hours=2)
        self.assertEqual(backdating.window_hours(self.org.pk, between), 24)
        self.assertEqual(backdating.window_hours(self.org.pk), 0)
        return between


class BackdatingWindowTests(BackdatingCase):
    def test_the_window_starts_at_zero_and_each_change_is_a_revision(self):
        self.assertEqual(backdating.window_hours(self.org.pk), 0)
        self.assertEqual(self.set_window(24)["revision"], 1)
        self.assertEqual(backdating.window_hours(self.org.pk), 24)
        self.assertEqual(
            self.refusal(backdating.set_window, window_hours=48, revision=0), "STALE_REVISION"
        )
        self.assertEqual(
            self.refusal(backdating.set_window, window_hours=24, revision=1), "NO_CHANGE"
        )
        for value in (-1, 721, True, "24", 2.5, None):
            with self.subTest(value=value):
                self.assertEqual(
                    self.refusal(backdating.set_window, window_hours=value, revision=1),
                    "INVALID_WINDOW",
                )
        self.assertEqual(
            self.refusal(backdating.set_window, window_hours=48, revision=-1), "INVALID_REVISION"
        )
        self.set_window(0)
        self.assertEqual(backdating.window_hours(self.org.pk), 0)
        rows = backdating.history(self.org.pk)
        self.assertEqual([(row.revision, row.window_hours) for row in rows], [(2, 0), (1, 24)])
        self.assertEqual(rows[0].actor_user, self.admin)
        event = AuditEvent.objects.get(
            target_type="INVENTORY_BACKDATING_WINDOW", target_id=rows[0].pk
        )
        self.assertEqual(event.prior_snapshot["values"], {"window_hours": 24, "revision": 1})
        self.assertEqual(event.new_snapshot["values"], {"window_hours": 0, "revision": 2})

    def test_only_inventory_settings_at_the_agency_root_changes_it(self):
        with self.assertRaises(CommandDenied):
            self.set_window(24, actor=self.supervisor)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=backdating.COMMAND, outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        # Inventory settings is a root-only permission: a grant at a location is refused.
        with self.assertRaises(CommandRefused) as caught:
            self.allow("inventory_settings", self.shelf)
        self.assertEqual(caught.exception.reason_code, "ROOT_PERMISSION_REQUIRED")
        self.allow("inventory_settings")
        self.set_window(24, actor=self.supervisor)
        self.assertEqual(backdating.window_hours(self.org.pk), 24)

    def test_replaying_an_operation_writes_one_revision(self):
        context = self.context(self.admin)
        with test_agency_modules({INVENTORY}):
            first = backdating.set_window(window_hours=12, revision=0, **context)
            again = backdating.set_window(window_hours=12, revision=0, **context)
        self.assertEqual(first.body, again.body)
        self.assertTrue(again.replayed)
        self.assertEqual(InventoryBackdatingWindow.objects.count(), 1)

    def raw_window(self, command_id, revision=1):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO inventory_backdating_window (id, organization_id, revision, "
                "window_hours, command_id, actor_user_id, actor_roles_at_time, "
                "actor_custom_roles_at_time, actor_custom_role_names_at_time, recorded_at) "
                "VALUES (%s, %s, %s, 48, %s, %s, '[]', '[]', '[]', %s)",
                [
                    str(uuid4()),
                    str(self.org.pk),
                    revision,
                    command_id,
                    str(self.admin.pk),
                    timezone.now(),
                ],
            )

    def test_the_database_refuses_a_revision_without_its_command(self):
        # No command at all: the trigger finds no running window command.
        with transaction.atomic(), self.assertRaises(DatabaseError):
            self.raw_window(str(uuid4()))
        # Another command's receipt, here a posting's, is not a window command.
        transaction_id = self.post("RECEIPT", [self.line(self.shelf, 1)])
        posting = LedgerTransaction.objects.get(pk=transaction_id)
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a backdating window is set by its command"),
        ):
            self.raw_window(str(posting.command_id))
        self.assertFalse(InventoryBackdatingWindow.objects.exists())

    def test_the_database_keeps_revisions_to_their_command(self):
        self.set_window(24)
        row = InventoryBackdatingWindow.objects.get()
        # The completed command's receipt is not reused for another revision.
        with (
            transaction.atomic(),
            self.assertRaisesRegex(DatabaseError, "a backdating window is set by its command"),
        ):
            self.raw_window(str(row.command_id), revision=2)
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryBackdatingWindow.objects.filter(pk=row.pk).update(window_hours=48)
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryBackdatingWindow.objects.filter(pk=row.pk).delete()
        self.assertEqual(InventoryBackdatingWindow.objects.get().window_hours, 24)

    def test_another_agencys_window_does_not_apply_here(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        admin = User.objects.create(
            organization=other,
            idp_issuer="https://accounts.google.com",
            idp_subject="other-admin",
            email="other-admin@example.test",
            display_name="Other admin",
        )
        with transaction.atomic():
            grant_initial_crew(user=admin, command_id=str(uuid4()))
        call_command(
            "bootstrap_administrator", organization=other.pk, user=admin.pk, stdout=io.StringIO()
        )
        bootstrap_inventory_access(str(other.pk))
        context = {**self.context(admin), "organization_id": str(other.pk)}
        with test_agency_modules({INVENTORY}):
            backdating.set_window(window_hours=720, revision=0, **context)
        self.assertEqual(backdating.window_hours(other.pk), 720)
        self.assertEqual(backdating.window_hours(self.org.pk), 0)
        self.allow("manage_stock", self.shelf)
        self.assertEqual(
            self.refused(
                "RECEIPT",
                [self.line(self.shelf, 1)],
                actor=self.supervisor,
                effective_at=self.ago(hours=2),
            ),
            "BACKDATING_REASON_REQUIRED",
        )

    def test_reverse_guard_refuses_while_a_window_exists(self):
        rules = importlib.import_module("cya.inventory.migrations.0068_backdating_window_rules")
        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_window_rows(live_apps, editor)
        self.set_window(24)
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_window_rows(live_apps, editor)


def clock_at(instant):
    """Pin the command receipt clock, as a host clock that went back would set it."""
    return mock.patch(
        "cya.core.audit_repository.timezone",
        SimpleNamespace(now=mock.Mock(return_value=instant)),
    )


class BackdatingWindowClockTests(BackdatingCase):
    def test_a_revision_is_in_force_from_its_recorded_instant_even_after_the_clock_went_back(self):
        self.set_window(24)
        first = backdating.current_window(self.org.pk)
        with clock_at(first.recorded_at - datetime.timedelta(hours=1)):
            self.set_window(48)
        second = backdating.current_window(self.org.pk)
        self.assertEqual(second.revision, 2)
        before_both = first.recorded_at - datetime.timedelta(hours=2)
        between = first.recorded_at - datetime.timedelta(minutes=30)
        self.assertEqual(backdating.window_hours(self.org.pk, before_both), 0)
        self.assertEqual(backdating.window_hours(self.org.pk, between), 48)
        # Once both are in force, the newer revision is.
        self.assertEqual(backdating.window_hours(self.org.pk, first.recorded_at), 48)
        self.assertEqual(backdating.window_hours(self.org.pk), 48)


class BackdatedPostingTests(BackdatingCase):
    def test_within_the_window_a_posting_needs_neither_the_override_nor_a_reason(self):
        self.set_window(24)
        self.allow("manage_stock", self.shelf)
        earlier = self.ago(hours=2)
        transaction_id = self.post(
            "RECEIPT", [self.line(self.shelf, 3)], actor=self.supervisor, effective_at=earlier
        )
        row = LedgerTransaction.objects.get(pk=transaction_id)
        self.assertEqual(row.effective_at, earlier)
        self.assertGreater(row.recorded_at, earlier)
        self.assertEqual(row.reason, "")
        self.assertEqual(self.balance(self.shelf), 3)
        event = AuditEvent.objects.get(target_type="LEDGER_TRANSACTION", target_id=transaction_id)
        self.assertEqual(
            event.new_snapshot["values"]["backdating"],
            {"window_hours": 24, "beyond_window": False},
        )

    def test_beyond_the_window_a_posting_needs_a_reason_and_the_override(self):
        self.set_window(24)
        self.allow("manage_stock", self.shelf)
        earlier = self.ago(hours=25)
        lines = [self.line(self.shelf, 3)]
        self.assertEqual(
            self.refused("RECEIPT", lines, actor=self.supervisor, effective_at=earlier),
            "BACKDATING_REASON_REQUIRED",
        )
        with self.assertRaises(CommandDenied):
            self.post("RECEIPT", lines, actor=self.supervisor, effective_at=earlier, reason=WHY)
        self.assertTrue(
            AuditEvent.objects.filter(
                action="LEDGER_POST", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        self.allow("backdate_beyond_window", self.shelf)
        transaction_id = self.post(
            "RECEIPT", lines, actor=self.supervisor, effective_at=earlier, reason=WHY
        )
        self.assertEqual(LedgerTransaction.objects.get(pk=transaction_id).reason, WHY)
        event = AuditEvent.objects.get(target_type="LEDGER_TRANSACTION", target_id=transaction_id)
        self.assertTrue(event.new_snapshot["values"]["backdating"]["beyond_window"])

    def test_a_transfer_beyond_the_window_needs_the_override_at_both_ends(self):
        self.set_window(1)
        self.post("RECEIPT", [self.line(self.shelf, 5)], effective_at=self.ago(hours=6), reason=WHY)
        self.allow("manage_stock", self.shelf)
        self.allow("manage_stock", self.cabinet)
        self.allow("backdate_beyond_window", self.shelf)
        line = self.line(self.shelf, 2, destination_location_id=self.cabinet)
        # Within the window it needs only manage stock at both ends.
        self.post("TRANSFER", [line], actor=self.supervisor, effective_at=self.ago(minutes=30))
        why = {"effective_at": self.ago(hours=3), "reason": WHY}
        with self.assertRaises(CommandDenied):
            self.post("TRANSFER", [line], actor=self.supervisor, **why)
        self.allow("backdate_beyond_window", self.cabinet)
        self.post("TRANSFER", [line], actor=self.supervisor, **why)
        self.assertEqual((self.balance(self.shelf), self.balance(self.cabinet)), (1, 4))

    def test_with_a_window_of_zero_any_earlier_instant_needs_the_override(self):
        self.allow("manage_stock", self.shelf)
        earlier = self.ago(minutes=1)
        lines = [self.line(self.shelf, 1)]
        self.assertEqual(
            self.refused("RECEIPT", lines, actor=self.supervisor, effective_at=earlier),
            "BACKDATING_REASON_REQUIRED",
        )
        with self.assertRaises(CommandDenied):
            self.post("RECEIPT", lines, actor=self.supervisor, effective_at=earlier, reason=WHY)
        self.assertFalse(LedgerTransaction.objects.exists())

    def test_a_posting_recorded_before_a_revision_uses_the_window_in_force_then(self):
        """A clock that went back records the posting before the 24-hour revision: the window
        then was 0, so the posting needs a reason and the override, as it did before."""
        self.set_window(24)
        revision = backdating.current_window(self.org.pk)
        recorded = revision.recorded_at - datetime.timedelta(hours=1)
        earlier = revision.recorded_at - datetime.timedelta(hours=3)
        self.allow("manage_stock", self.shelf)
        lines = [self.line(self.shelf, 3)]
        with clock_at(recorded):
            self.assertEqual(
                self.refused("RECEIPT", lines, actor=self.supervisor, effective_at=earlier),
                "BACKDATING_REASON_REQUIRED",
            )
            with self.assertRaises(CommandDenied):
                self.post("RECEIPT", lines, actor=self.supervisor, effective_at=earlier, reason=WHY)
        self.assertFalse(LedgerTransaction.objects.exists())
        self.allow("backdate_beyond_window", self.shelf)
        with clock_at(recorded):
            transaction_id = self.post(
                "RECEIPT", lines, actor=self.supervisor, effective_at=earlier, reason=WHY
            )
        self.assertEqual(LedgerTransaction.objects.get(pk=transaction_id).recorded_at, recorded)
        event = AuditEvent.objects.get(target_type="LEDGER_TRANSACTION", target_id=transaction_id)
        self.assertEqual(
            event.new_snapshot["values"]["backdating"],
            {"window_hours": 0, "beyond_window": True},
        )

    def test_a_future_instant_is_refused_inside_the_window_too(self):
        self.set_window(24)
        self.assertEqual(
            self.refused("RECEIPT", [self.line(self.shelf, 1)], effective_at=self.ago(hours=-1)),
            "EFFECTIVE_AT_IN_FUTURE",
        )

    def test_a_posting_is_judged_at_its_recorded_instant_when_the_clock_stepped_back(self):
        """The newest window is 0, but the clock steps back before the receipt is written, so the
        posting is recorded under the 24-hour window: it is within it and needs neither the
        override nor a reason, and its audit says so."""
        between = self.stepped_back_windows()
        self.allow("manage_stock", self.shelf)
        earlier = between - datetime.timedelta(minutes=30)
        lines = [self.line(self.shelf, 1)]
        # Recorded now, under the window of 0, it is beyond the window.
        self.assertEqual(
            self.refused("RECEIPT", lines, actor=self.supervisor, effective_at=earlier),
            "BACKDATING_REASON_REQUIRED",
        )
        with clock_at(between):
            plain = self.post("RECEIPT", lines, actor=self.supervisor, effective_at=earlier)
            given = self.post(
                "RECEIPT", lines, actor=self.supervisor, effective_at=earlier, reason=WHY
            )
        for transaction_id in (plain, given):
            row = LedgerTransaction.objects.get(pk=transaction_id)
            self.assertEqual((row.effective_at, row.recorded_at), (earlier, between))
            event = AuditEvent.objects.get(
                target_type="LEDGER_TRANSACTION", target_id=transaction_id
            )
            self.assertEqual(
                event.new_snapshot["values"]["backdating"],
                {"window_hours": 24, "beyond_window": False},
            )
        self.assertEqual(self.balance(self.shelf), 2)

    def test_a_backdated_withdrawal_is_checked_at_every_later_instant(self):
        self.set_window(24)
        self.post("RECEIPT", [self.line(self.shelf, 5)], effective_at=self.ago(hours=3))
        self.post("WITHDRAWAL", [self.line(self.shelf, 4)], effective_at=self.ago(hours=1))
        self.post("RECEIPT", [self.line(self.shelf, 10)])
        # 11 are there now, but taking 3 two hours ago would leave the withdrawal an hour ago
        # short (LCR-2, MOV-6: a backdated withdrawal is refused, never floored).
        self.assertEqual(
            self.refused("WITHDRAWAL", [self.line(self.shelf, 3)], effective_at=self.ago(hours=2)),
            "INSUFFICIENT_STOCK",
        )
        self.assertEqual(self.balance(self.shelf), 11)
        self.post("WITHDRAWAL", [self.line(self.shelf, 1)], effective_at=self.ago(hours=2))
        self.assertEqual(self.balance(self.shelf), 10)

    def test_a_backdated_line_comes_after_the_lines_already_at_its_instant(self):
        self.set_window(24)
        instant = self.ago(hours=3)
        self.post("RECEIPT", [self.line(self.shelf, 5)], effective_at=instant)
        self.post("RECEIPT", [self.line(self.shelf, 5)], effective_at=self.ago(hours=1))
        # Recorded now, the withdrawal comes after the receipt effective at its instant: 5 less
        # 2, then 5 more. Before the receipt it would have gone negative.
        self.post("WITHDRAWAL", [self.line(self.shelf, 2)], effective_at=instant)
        self.assertEqual(self.balance(self.shelf), 8)

    def test_a_backdated_line_takes_its_replay_place_among_lines_recorded_with_it(self):
        """LCR-2: a backdated line that shares an existing line's effective and recorded instants
        is checked where costs replay it, by transaction id, before or after that line."""
        self.set_window(24)
        recorded = SimpleNamespace(now=mock.Mock(return_value=timezone.now()))
        instant = self.ago(hours=2)
        ids = {n: f"00000000-0000-4000-8000-00000000000{n}" for n in range(1, 5)}
        # L1's withdrawal sorts before its receipt, L2's after.
        for lot, receipt_id, withdrawal_id in (("L1", ids[2], ids[1]), ("L2", ids[3], ids[4])):
            self.post(
                "RECEIPT", [self.line(self.shelf, 2, lot=lot)], effective_at=self.ago(hours=3)
            )
            with (
                mock.patch("cya.core.audit_repository.timezone", recorded),
                mock.patch("cya.inventory.ledger.new_id", return_value=receipt_id),
            ):
                self.post("RECEIPT", [self.line(self.shelf, 5, lot=lot)], effective_at=instant)
            self.post(
                "WITHDRAWAL", [self.line(self.shelf, 4, lot=lot)], effective_at=self.ago(hours=1)
            )
            taken = [self.line(self.shelf, 3, lot=lot)]
            with (
                mock.patch("cya.core.audit_repository.timezone", recorded),
                mock.patch("cya.inventory.ledger.new_id", return_value=withdrawal_id),
            ):
                if lot == "L1":
                    # Before the receipt, 2 less 3 goes negative.
                    self.assertEqual(
                        self.refused("WITHDRAWAL", taken, effective_at=instant),
                        "INSUFFICIENT_STOCK",
                    )
                else:
                    # After it: 2 and 5, less 3, less the 4 an hour ago, leaves 0.
                    self.post("WITHDRAWAL", taken, effective_at=instant)
            self.assertEqual(self.balance(self.shelf, lot=lot), 3 if lot == "L1" else 0)

    def test_lines_at_one_instant_are_checked_in_the_order_costs_replay_them(self):
        """LCR-2: lines with equal effective and recorded instants are walked as costs replays
        them (``costs.REPLAY_ORDER``), by transaction id, not by quantity."""
        self.set_window(24)
        # Ids that differ only in their last group, so they sort the same way however the
        # database orders UUIDs: L1 replays its withdrawal first, L2 its receipt.
        ids = {n: f"00000000-0000-4000-8000-00000000000{n}" for n in range(1, 5)}
        for lot, out_id, in_id, outcome in (
            ("L1", ids[1], ids[2], "INSUFFICIENT_STOCK"),
            ("L2", ids[4], ids[3], None),
        ):
            lines = [self.line(self.shelf, 5, lot=lot)]
            self.post("RECEIPT", lines, effective_at=self.ago(hours=3))
            instant = self.ago(hours=2)
            # A withdrawal of 5 and a receipt of 5, both effective and recorded at one instant.
            recorded = SimpleNamespace(now=mock.Mock(return_value=timezone.now()))
            with mock.patch("cya.core.audit_repository.timezone", recorded):
                with mock.patch("cya.inventory.ledger.new_id", return_value=out_id):
                    self.post("WITHDRAWAL", lines, effective_at=instant)
                with mock.patch("cya.inventory.ledger.new_id", return_value=in_id):
                    self.post("RECEIPT", lines, effective_at=instant)
            replayed = [
                str(transaction_id)
                for transaction_id in LedgerLine.objects.filter(
                    ledger_transaction_id__in=(out_id, in_id)
                )
                .order_by(*costs.REPLAY_ORDER)
                .values_list("ledger_transaction_id", flat=True)
            ]
            self.assertEqual(replayed, sorted((out_id, in_id)))
            # Taking 3 before them leaves 2: enough only when the receipt is replayed first.
            taken = [self.line(self.shelf, 3, lot=lot)]
            earlier = self.ago(hours=2, minutes=30)
            if outcome:
                self.assertEqual(self.refused("WITHDRAWAL", taken, effective_at=earlier), outcome)
                self.assertEqual(self.balance(self.shelf, lot=lot), 5)
            else:
                self.post("WITHDRAWAL", taken, effective_at=earlier)
                self.assertEqual(self.balance(self.shelf, lot=lot), 2)

    def test_backdating_sends_nothing_for_the_past_and_alerts_read_the_present(self):
        """LCR-4, AC-51(2): no record outside the ledger's own; the threshold reads now.

        Every model of the inspection, check, obligation, seal, kit, deficiency and
        notification apps is counted, so no inspection, obligation, seal, deficiency
        acknowledgment or notification is created; so are the property assignment models,
        where a property acknowledgment would be recorded. Inventory has no approval record.
        """
        self.set_window(24)
        self.invoke(
            thresholds.set_threshold,
            scope="DIRECT",
            location_id=self.shelf,
            item_id=self.item_id,
            minimum=5,
            revision=0,
        )
        before = self.outside_records()
        self.post("RECEIPT", [self.line(self.shelf, 10)], effective_at=self.ago(hours=3))
        self.post("WITHDRAWAL", [self.line(self.shelf, 8)], effective_at=self.ago(hours=2))
        self.post(
            "RECEIPT", [self.line(self.shelf, 1)], effective_at=self.ago(hours=30), reason=WHY
        )
        after = self.outside_records()
        self.assertEqual(after, before)
        states, _visibility = thresholds.states_for(self.admin)
        (state,) = states
        self.assertEqual((state.usable, state.status), (3, thresholds.BELOW_MINIMUM))

    def outside_records(self):
        """Row counts of every model that backdating must never create (LCR-4)."""
        models = [
            model
            for label in OUTSIDE_APPS
            for model in live_apps.get_app_config(label).get_models()
        ]
        models += [PropertyAssignment, PropertyAssignmentEvent]
        return {model._meta.label: model._default_manager.count() for model in models}


class BackdatedCorrectionTests(BackdatingCase):
    def test_a_correction_inside_the_window_needs_only_adjust(self):
        self.set_window(24)
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.allow("adjust", self.shelf)
        self.correct(receipt, 1, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 9)
        event = AuditEvent.objects.filter(target_type="LEDGER_CORRECTION").get()
        self.assertEqual(event.new_snapshot["values"]["beyond_window"], False)

    def test_a_correction_beyond_the_window_needs_the_override(self):
        self.set_window(1)
        receipt = self.post(
            "RECEIPT", [self.line(self.shelf, 10)], effective_at=self.ago(hours=2), reason=WHY
        )
        self.allow("adjust", self.shelf)
        with self.assertRaises(CommandDenied):
            self.correct(receipt, 1, actor=self.supervisor)
        self.allow("backdate_beyond_window", self.shelf)
        self.correct(receipt, 1, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 9)

    def test_a_correction_recorded_before_a_revision_uses_the_window_in_force_then(self):
        receipt = self.post(
            "RECEIPT", [self.line(self.shelf, 10)], effective_at=self.ago(hours=2), reason=WHY
        )
        posted = LedgerTransaction.objects.get(pk=receipt).recorded_at
        self.set_window(24)
        revision = backdating.current_window(self.org.pk)
        # Recorded after the receipt but before the 24-hour revision, whose window would allow it.
        recorded = posted + (revision.recorded_at - posted) / 2
        self.assertLess(recorded, revision.recorded_at)
        self.allow("adjust", self.shelf)
        with clock_at(recorded), self.assertRaises(CommandDenied):
            self.correct(receipt, 1, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 10)
        self.allow("backdate_beyond_window", self.shelf)
        with clock_at(recorded):
            self.correct(receipt, 1, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 9)
        event = AuditEvent.objects.get(target_type="LEDGER_CORRECTION", outcome="SUCCEEDED")
        self.assertEqual(event.new_snapshot["values"]["window_hours"], 0)
        self.assertIs(event.new_snapshot["values"]["beyond_window"], True)

    def test_a_correction_recorded_before_the_corrected_instant_is_refused(self):
        """A clock that went back past the corrected posting's effective instant: the reversal
        would be effective after its own recorded instant, so it is refused with nothing written."""
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        effective = LedgerTransaction.objects.get(pk=receipt).effective_at
        self.allow("adjust", self.shelf)
        self.allow("backdate_beyond_window", self.shelf)
        with clock_at(effective - datetime.timedelta(minutes=1)):
            self.assertEqual(
                self.correction_refused(receipt, 1, actor=self.supervisor),
                "EFFECTIVE_AT_IN_FUTURE",
            )
        self.assertEqual(self.balance(self.shelf), 10)
        self.assertFalse(LedgerTransaction.objects.filter(corrects_id=receipt).exists())
        self.assertFalse(
            AuditEvent.objects.filter(target_type="LEDGER_CORRECTION", outcome="SUCCEEDED").exists()
        )

    def test_a_correction_is_judged_at_its_recorded_instant_when_the_clock_stepped_back(self):
        """As for a posting: recorded under the 24-hour window, the correction is within it and
        needs only adjust, though the newest window is 0."""
        between = self.stepped_back_windows()
        with clock_at(between - datetime.timedelta(minutes=5)):
            receipt = self.post(
                "RECEIPT",
                [self.line(self.shelf, 10)],
                effective_at=between - datetime.timedelta(minutes=30),
            )
        self.allow("adjust", self.shelf)
        # Recorded now, under the window of 0, it is beyond the window.
        with self.assertRaises(CommandDenied):
            self.correct(receipt, 1, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 10)
        with clock_at(between):
            self.correct(receipt, 1, actor=self.supervisor)
        self.assertEqual(self.balance(self.shelf), 9)
        event = AuditEvent.objects.get(target_type="LEDGER_CORRECTION", outcome="SUCCEEDED")
        self.assertEqual(event.new_snapshot["values"]["window_hours"], 24)
        self.assertIs(event.new_snapshot["values"]["beyond_window"], False)


class BackdatedCorrectionPageTests(BackdatingCase):
    call = CorrectionPageTests.call

    def test_the_page_says_when_a_correction_needs_the_override(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10)])
        self.allow("view_stock", self.shelf)
        self.allow("adjust", self.shelf)
        response = self.call(self.supervisor, receipt)
        self.assertContains(response, "earlier than the agency's backdating window allows")
        self.assertNotContains(response, "Correct this transaction")
        self.set_window(24)
        response = self.call(self.supervisor, receipt)
        self.assertContains(response, "Correct this transaction")

    def test_a_partial_override_still_corrects_lines_where_it_is_held(self):
        receipt = self.post("RECEIPT", [self.line(self.shelf, 10), self.line(self.cabinet, 5)])
        for location in (self.shelf, self.cabinet):
            self.allow("view_stock", location)
            self.allow("adjust", location)
        self.allow("backdate_beyond_window", self.shelf)
        response = self.call(self.supervisor, receipt)
        self.assertContains(response, "Correct this transaction")
        self.assertContains(response, "You have it at only some of this transaction's locations")
        shelf, cabinet = self.lines(receipt)

        def correct(line):
            data = {
                "operation_id": str(uuid4()),
                "revision": "0",
                "action": "correct",
                f"reverse-{line.pk}": "1",
                "reason": WHY,
            }
            return self.call(self.supervisor, receipt, "post", data)

        self.assertEqual(correct(cabinet).status_code, 403)
        self.assertEqual(self.balance(self.cabinet), 5)
        self.assertEqual(correct(shelf).status_code, 302)
        self.assertEqual(self.balance(self.shelf), 9)


class BackdatingPageTests(BackdatingCase):
    def call(self, user, data=None):
        factory = RequestFactory()
        path = "/inventory/backdating/"
        request = factory.post(path, data) if data is not None else factory.get(path)
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return backdating_window(request)

    def test_the_page_needs_inventory_settings_at_the_root(self):
        self.assertEqual(self.call(self.supervisor).status_code, 403)
        page = self.call(self.admin)
        self.assertContains(page, "The window is <strong>0 hours</strong>", html=False)
        self.assertContains(page, "has never been changed")

    def test_the_page_changes_the_window_and_shows_its_history(self):
        with test_agency_modules({INVENTORY}):
            auditors = self.invoke(create_custom_role, name="Synthetic stock auditors").body[
                "custom_role_id"
            ]
            self.invoke(
                assign_custom_role,
                custom_role_id=auditors,
                user_id=str(self.admin.pk),
                assigned=True,
            )
        data = {"operation_id": str(uuid4()), "window_hours": "36", "revision": "0"}
        response = self.call(self.admin, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(backdating.window_hours(self.org.pk), 36)
        page = self.call(self.admin)
        self.assertContains(page, "36 hours")
        self.assertContains(page, "revision 1")
        # The revision names the roles its actor held when it was recorded.
        revision = backdating.current_window(self.org.pk)
        self.assertEqual(revision.actor_custom_roles_at_time, [str(auditors)])
        self.assertEqual(revision.actor_custom_role_names_at_time, ["Synthetic stock auditors"])
        held = ", ".join(ROLE_LABELS[role] for role in revision.actor_roles_at_time)
        self.assertIn("ADMINISTRATOR", revision.actor_roles_at_time)
        self.assertContains(page, f"Roles held then: {held}.")
        self.assertContains(page, "Custom roles held then: Synthetic stock auditors.")
        stale = {"operation_id": str(uuid4()), "window_hours": "12", "revision": "0"}
        self.assertContains(self.call(self.admin, stale), "Someone else changed", status_code=409)
        for bad in ("", "x", "-1", "721", "1.5"):
            with self.subTest(bad=bad):
                data = {"operation_id": str(uuid4()), "window_hours": bad, "revision": "1"}
                response = self.call(self.admin, data)
                self.assertIn(response.status_code, (400, 409))
        self.assertEqual(backdating.window_hours(self.org.pk), 36)
        # A later rename does not change what the earlier revision says was held then, even
        # when the clock has moved back and the rename is recorded before that revision.
        rolled_back = revision.recorded_at - datetime.timedelta(hours=1)
        with (
            test_agency_modules({INVENTORY}),
            mock.patch(
                "cya.core.audit_repository.timezone",
                SimpleNamespace(now=mock.Mock(return_value=rolled_back)),
            ),
        ):
            self.invoke(rename_custom_role, role_id=auditors, name="Synthetic stock counters")
        data = {"operation_id": str(uuid4()), "window_hours": "48", "revision": "1"}
        self.assertEqual(self.call(self.admin, data).status_code, 302)
        page = self.call(self.admin).content.decode()
        newer, older = page.split("(revision 2,")[1].split("(revision 1,")
        self.assertIn("Custom roles held then: Synthetic stock counters.", newer)
        self.assertIn("Custom roles held then: Synthetic stock auditors.", older)
        self.assertNotIn("Synthetic stock auditors", newer)
        self.assertNotIn("Synthetic stock counters", older)
