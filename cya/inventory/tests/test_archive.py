"""Logical archive and legal holds (SPEC 10.12 IRP-5, IRP-6, AC-56(3); issue #606)."""

import datetime
import io
from unittest import mock

from django.core.management import call_command
from django.db import DatabaseError, transaction
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.inventory import archive, reconciliation
from cya.inventory.archive_views import archive_settings
from cya.inventory.models import (
    ArchiveEvent,
    InventoryArchiveRule,
    InventoryWithdrawal,
    LegalHold,
)
from cya.inventory.tests.test_counts import CountCase
from cya.inventory.tests.test_withdrawals import WithdrawalCase
from cya.inventory.withdrawal_views import withdrawal_list
from cya.routing.modules import INVENTORY, test_agency_modules

LATER_ON = datetime.timedelta(days=800)


def later():
    return timezone.now() + LATER_ON


class ArchiveCase(WithdrawalCase):
    def draft(self, quantity, group):
        return self.wdraft([self.wline(quantity, picks=[self.pick(group, quantity)])])

    def posted(self, quantity=1):
        withdrawal_id = self.draft(quantity, self.stock(quantity))
        self.submit(withdrawal_id)
        return withdrawal_id

    def rule(self, months=12, record_type="WITHDRAWAL", revision=0, actor=None):
        return self.invoke(
            archive.set_rule,
            actor,
            record_type=record_type,
            after_months=months,
            revision=revision,
        )

    def job(self, now=None):
        with test_agency_modules({INVENTORY}):
            return archive.run_job(str(self.org.pk), now=now or later())

    def hold(self, record_id="", record_type="WITHDRAWAL", actor=None):
        self.invoke(
            archive.place_hold,
            actor,
            record_type=record_type,
            record_id=record_id,
            reason="Synthetic hold",
        )
        return str(LegalHold.objects.get(event_type="PLACED", record_id=record_id).hold_id)

    def release(self, hold_id):
        self.invoke(archive.release_hold, hold_id=hold_id, reason="Synthetic release")

    def restore(self, record_id, actor=None):
        self.invoke(
            archive.restore_record,
            actor,
            record_type="WITHDRAWAL",
            record_id=record_id,
            reason="Synthetic restore",
        )

    def archive_now(self, record_id, actor=None):
        self.invoke(archive.archive_record, actor, record_type="WITHDRAWAL", record_id=record_id)

    def listed(self, show_archived=False):
        rows = archive.hide(
            InventoryWithdrawal.objects.all(),
            str(self.org.pk),
            "WITHDRAWAL",
            show_archived=show_archived,
        )
        return {str(row.pk) for row in rows}


class RuleAndJobTests(ArchiveCase):
    def test_records_are_kept_until_a_rule_makes_them_due(self):
        withdrawal_id = self.posted()
        self.assertEqual(self.job().archived, 0)
        self.rule(12)
        self.assertEqual(self.job(now=timezone.now()).archived, 0)
        self.assertIn(withdrawal_id, self.listed())

    def test_the_job_archives_a_due_record_once_and_nothing_is_deleted(self):
        withdrawal_id = self.posted()
        draft = self.draft(1, self.stock(1))
        self.rule(12)
        self.assertEqual(self.job().archived, 1)
        self.assertEqual(self.job().archived, 0)
        self.assertEqual(self.listed(), {draft})
        self.assertEqual(self.listed(show_archived=True), {draft, withdrawal_id})
        (event,) = ArchiveEvent.objects.all()
        self.assertEqual((event.event_type, event.actor_user), ("ARCHIVED", None))
        audit = AuditEvent.objects.get(target_type="ARCHIVE_EVENT")
        self.assertEqual(audit.new_snapshot["values"]["record_id"], withdrawal_id)

    def test_a_restored_record_stays_until_someone_archives_it_again(self):
        withdrawal_id = self.posted()
        self.rule(1)
        self.job()
        self.restore(withdrawal_id)
        self.assertEqual(self.job().archived, 0)
        self.assertIn(withdrawal_id, self.listed())
        self.archive_now(withdrawal_id)
        self.assertNotIn(withdrawal_id, self.listed())
        self.assertEqual(
            list(ArchiveEvent.objects.order_by("sequence").values_list("event_type", flat=True)),
            ["ARCHIVED", "RESTORED", "ARCHIVED"],
        )

    def test_the_command_runs_the_job_for_the_agency(self):
        self.posted()
        self.rule(1)
        output = io.StringIO()
        with (
            test_agency_modules({INVENTORY}),
            mock.patch("cya.inventory.archive.timezone.now", return_value=later()),
        ):
            call_command("archive_inventory_records", stdout=output)
        self.assertIn(f"{self.org.pk}: archived=1 skipped=0", output.getvalue())

    def test_every_record_type_has_a_page_and_the_job_can_search_it(self):
        for record_type, spec in archive.TYPES.items():
            with self.subTest(record_type=record_type):
                self.assertTrue(reverse(spec.url_name, args=[str(new_id())]))
                self.rule(1, record_type=record_type)
        self.assertEqual(self.job().archived, 0)

    def test_records_with_open_work_do_not_keep_newer_ones_waiting(self):
        group = self.stock(2)
        first, short = self.draft(2, group), self.draft(2, group)
        self.submit(first)
        self.submit(short)  # an overdraw discrepancy, older than the next withdrawal
        newer = self.posted()
        self.rule(1)
        with test_agency_modules({INVENTORY}):
            for _run in range(2):
                archive.run_job(str(self.org.pk), now=later(), limit=1)
        self.assertEqual(set(self.listed()), {short})
        self.assertIn(newer, self.listed(show_archived=True))

    def test_blocked_candidates_beyond_the_window_do_not_keep_others_waiting(self):
        blocked, newer = self.posted(), self.posted()
        self.rule(1)
        real = archive.has_open_work

        def has_open_work(record_type, record):
            return str(record.pk) == blocked or real(record_type, record)

        with (
            test_agency_modules({INVENTORY}),
            mock.patch.object(archive, "CANDIDATES_PER_ARCHIVE", 1),
            mock.patch.object(archive, "has_open_work", has_open_work),
        ):
            for day in range(2):
                archive.run_job(
                    str(self.org.pk), now=later() + datetime.timedelta(days=day), limit=1
                )
        self.assertEqual(self.listed(), {blocked})
        self.assertIn(newer, self.listed(show_archived=True))

    def test_months_are_calendar_months(self):
        end_of_march = datetime.datetime(2026, 3, 31, 12, tzinfo=datetime.UTC)
        self.assertEqual(archive.months_before(end_of_march, 1).date().isoformat(), "2026-02-28")
        self.assertEqual(archive.months_before(end_of_march, 15).date().isoformat(), "2024-12-31")


class HoldAndRefusalTests(ArchiveCase):
    def test_a_hold_on_the_record_or_its_type_stops_archiving_until_released(self):
        withdrawal_id = self.posted()
        self.rule(1)
        for held in (withdrawal_id, ""):
            with self.subTest(held=held):
                hold_id = self.hold(held)
                self.assertEqual(self.job().archived, 0)
                self.assertEqual(
                    self.refusal(
                        archive.archive_record,
                        record_type="WITHDRAWAL",
                        record_id=withdrawal_id,
                    ),
                    "LEGAL_HOLD",
                )
                self.release(hold_id)
        self.assertEqual(
            self.refusal(archive.release_hold, hold_id=hold_id, reason="Synthetic"),
            "HOLD_RELEASED",
        )
        self.assertEqual(self.job().archived, 1)

    def test_drafts_and_records_with_an_open_discrepancy_are_refused(self):
        group = self.stock(2)
        draft = self.draft(1, group)
        first, short = self.draft(2, group), self.draft(2, group)
        self.submit(first)
        self.submit(short)  # the shelf is already empty: an overdraw discrepancy
        for record_id, reason in ((draft, "RECORD_NOT_FINISHED"), (short, "OPEN_WORK")):
            with self.subTest(reason=reason):
                self.assertEqual(
                    self.refusal(
                        archive.archive_record, record_type="WITHDRAWAL", record_id=record_id
                    ),
                    reason,
                )
        self.rule(1)
        report = self.job()
        self.assertEqual((report.archived, report.skipped), (1, 0))

    def test_bad_requests_are_refused_and_write_nothing(self):
        cases = (
            (archive.set_rule, {"record_type": "STOCK", "after_months": 1, "revision": 0}),
            (archive.set_rule, {"record_type": "COUNT", "after_months": 0, "revision": 0}),
            (archive.set_rule, {"record_type": "COUNT", "after_months": 601, "revision": 0}),
            (archive.set_rule, {"record_type": "COUNT", "after_months": 1, "revision": 4}),
            (archive.set_rule, {"record_type": "COUNT", "after_months": None, "revision": 0}),
            (archive.place_hold, {"record_type": "COUNT", "record_id": "", "reason": " "}),
            (archive.place_hold, {"record_type": "COUNT", "record_id": "x", "reason": "a"}),
            (
                archive.place_hold,
                {"record_type": "COUNT", "record_id": str(new_id()), "reason": "a"},
            ),
            (archive.release_hold, {"hold_id": str(new_id()), "reason": "a"}),
            (
                archive.restore_record,
                {"record_type": "COUNT", "record_id": str(new_id()), "reason": "a"},
            ),
        )
        for command, arguments in cases:
            with self.subTest(command=command.__name__, **arguments):
                self.refusal(command, **arguments)
        self.assertFalse(InventoryArchiveRule.objects.exists())
        self.assertFalse(LegalHold.objects.exists())
        self.assertFalse(ArchiveEvent.objects.exists())

    def test_only_inventory_settings_at_the_agency_root_may_change_anything(self):
        withdrawal_id = self.posted()
        for attempt in (
            lambda: self.rule(1, actor=self.supervisor),
            lambda: self.hold(actor=self.supervisor),
            lambda: self.archive_now(withdrawal_id, actor=self.supervisor),
            lambda: self.restore(withdrawal_id, actor=self.supervisor),
        ):
            with self.assertRaises(CommandDenied):
                attempt()
        self.allow("inventory_settings")
        self.archive_now(withdrawal_id, actor=self.supervisor)
        self.assertNotIn(withdrawal_id, self.listed())

    def test_archive_history_is_append_only(self):
        withdrawal_id = self.posted()
        self.rule(1)
        self.hold(record_type="COUNT")
        self.archive_now(withdrawal_id)
        for model in (InventoryArchiveRule, ArchiveEvent, LegalHold):
            row = model.objects.get()
            for change in (
                lambda model=model, row=row: model.objects.filter(pk=row.pk).update(
                    record_type="AUDIT"
                ),
                lambda row=row: row.delete(),
            ):
                with self.subTest(model=model.__name__), self.assertRaises(DatabaseError):
                    with transaction.atomic():
                        change()


class PageTests(ArchiveCase):
    def call(self, view, user, path, data=None):
        factory = RequestFactory()
        request = factory.post(path, data) if data is not None else factory.get(path)
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request)

    def test_the_list_hides_an_archived_record_unless_asked(self):
        withdrawal_id = self.posted()
        self.archive_now(withdrawal_id)
        path = "/inventory/withdrawals/?show=posted"
        page = self.call(withdrawal_list, self.admin, path)
        self.assertNotContains(page, withdrawal_id)
        self.assertContains(page, "Show archived")
        page = self.call(withdrawal_list, self.admin, path + "&archived=1")
        self.assertContains(page, withdrawal_id)

    def test_the_settings_page_needs_the_permission_and_saves_a_rule(self):
        path = "/inventory/archive/"
        self.assertEqual(self.call(archive_settings, self.supervisor, path).status_code, 403)
        data = {
            "action": "rule",
            "record_type": "WITHDRAWAL",
            "after_months": "24",
            "revision": "0",
            "operation_id": str(new_id()),
        }
        response = self.call(archive_settings, self.admin, path, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(InventoryArchiveRule.objects.get().after_months, 24)
        bad = self.call(archive_settings, self.admin, path, {**data, "after_months": "soon"})
        self.assertEqual(bad.status_code, 400)

    def test_archiving_again_and_again_crowds_no_record_off_the_settings_page(self):
        first, second = self.posted(), self.posted()
        self.archive_now(first)
        self.archive_now(second)
        for _again in range(2):
            self.restore(second)
            self.archive_now(second)
        with mock.patch("cya.inventory.archive_views.MAX_SHOWN", 2):
            page = self.call(archive_settings, self.admin, "/inventory/archive/")
        self.assertContains(page, f"Withdrawals {first}")
        self.assertContains(page, f"Withdrawals {second}")

    def test_the_settings_page_lists_holds_and_archived_records(self):
        withdrawal_id = self.posted()
        self.archive_now(withdrawal_id)
        self.hold(record_type="COUNT")
        page = self.call(archive_settings, self.admin, "/inventory/archive/")
        self.assertContains(page, f"Withdrawals {withdrawal_id}")
        self.assertContains(page, "every record")


class CountArchiveTests(CountCase):
    def archive_count(self, count_id):
        return self.invoke(archive.archive_record, record_type="COUNT", record_id=count_id)

    def test_a_count_is_archived_only_once_reconciled(self):
        self.stock(3)
        count_id = self.open(location_id=self.shelf)["count_id"]
        self.record(count_id, [self.identity(3)])
        self.finish(count_id)
        self.assertEqual(
            self.refusal(archive.archive_record, record_type="COUNT", record_id=count_id),
            "OPEN_WORK",
        )
        row = archive.InventoryCount.objects.get(pk=count_id)
        self.invoke(reconciliation.reconcile_count, count_id=count_id, revision=row.revision)
        self.archive_count(count_id)
        self.assertEqual(ArchiveEvent.objects.get().record_type, "COUNT")
