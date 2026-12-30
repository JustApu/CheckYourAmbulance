"""The stored schedule of an asset's checklist (SPEC §11.12 EQC-8, issue #834)."""

import importlib
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, date, datetime, time, timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, connection, connections
from django.test import override_settings
from django.utils import timezone

from cya.accounts.models import Organization
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.equipment_maintenance import checklist_commands, schedules
from cya.equipment_maintenance.models import SCHEDULE_FIELDS, EquipmentCheckSchedule
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.check_schedule import DAY, HOUR
from cya.routing import schema
from cya.routing.modules import EQUIPMENT_MAINTENANCE, INVENTORY, test_agency_modules
from cya.testing.agency_case import AgencyCase, InventoryAuditCleanup, other_agency
from cya.testing.equipment_checks import confirm, open_equipment_checks

DAILY = {
    "repeat": "daily",
    "first_date": date(2026, 1, 1),
    "due_time": time(7),
    "window_seconds": HOUR,
    "grace_seconds": HOUR,
}
CHICAGO = "America/Chicago"
KINDS = {
    "every day": DAILY,
    "chosen days": {**DAILY, "repeat": "days_of_week", "weekdays": [0, 3, 6]},
    "days": {**DAILY, "repeat": "days", "every": 10, "window_seconds": DAY, "grace_seconds": DAY},
    "months": {
        **DAILY,
        "repeat": "months",
        "every": 1,
        "first_date": date(2027, 1, 31),
        "window_seconds": 3 * DAY,
        "grace_seconds": 3 * DAY,
    },
}


class ScheduleCase(InventoryAuditCleanup, AgencyCase):
    """An agency with only Equipment maintenance, and one asset with a published checklist."""

    def setUp(self):
        super().setUp()
        self.enterContext(open_equipment_checks())
        self.enterContext(test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(self.org.pk)))
        self.enterContext(test_agency_modules({EQUIPMENT_MAINTENANCE}))
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        self.asset_id = self.new_asset("MONITOR-3", "Cardiac monitor 3")
        self.checklist_id = self.publish(self.asset_id)

    def new_asset(self, tag, name, user=None):
        return assets.create_equipment_asset(
            values={"asset_tag": tag, "name": name},
            **admin_pages.context_ids(user or self.admin),
        ).body["asset_id"]

    def run_as(self, user, command, *, operation_id=None, **values):
        ids = admin_pages.context_ids(user)
        if operation_id:
            ids["operation_id"] = operation_id
        return confirm(command, user=user, **values, **ids)

    def publish(self, asset_id, user=None):
        user = user or self.admin
        draft = self.run_as(
            user,
            checklist_commands.save_checklist_draft,
            asset_id=asset_id,
            items=[{"name": "Power", "kind": "condition", "draft_item_id": str(uuid4())}],
        ).body
        return self.run_as(
            user,
            checklist_commands.publish_checklist_draft,
            asset_id=asset_id,
            expected_revision=draft["revision"],
            expected_draft_id=draft["draft_id"],
        ).body["checklist_id"]

    def set(self, *, user=None, operation_id=None, revision=0, **values):
        return self.run_as(
            user or self.admin,
            schedules.set_check_schedule,
            operation_id=operation_id,
            **{
                "asset_id": self.asset_id,
                "checklist_id": self.checklist_id,
                "expected_revision": revision,
                **DAILY,
                **values,
            },
        )

    def end(self, *, user=None, revision=1, reason="Not in use this winter", **values):
        return self.run_as(
            user or self.admin,
            schedules.end_check_schedule,
            **{
                "asset_id": self.asset_id,
                "checklist_id": self.checklist_id,
                "expected_revision": revision,
                "reason": reason,
                **values,
            },
        )

    def rows(self):
        return schedules.revisions(str(self.org.pk), self.checklist_id)

    def assertRefused(self, code, change, *args, field=None, **values):
        before = len(self.rows())
        with self.assertRaises(CommandRefused) as caught:
            change(*args, **values)
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual(getattr(caught.exception, "field", None), field)
        self.assertEqual(len(self.rows()), before)
        audited = AuditEvent.objects.filter(organization=self.org).latest("recorded_at", "id")
        self.assertTrue(
            AuditEvent.objects.filter(
                organization=self.org, outcome="FAILED", reason_code=code
            ).exists(),
            audited.reason_code,
        )


class ZoneScheduleCase(ScheduleCase):
    """The same, as the schema owner that changes the agency's time zone (issue #839)."""

    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(CYA_DATABASE_ROLE="schema_owner"))

    def change(self, zone=CHICAGO, effective_at=None):
        """The agency's transaction of a zone change, at once unless an instant is given."""
        spec = schema.zone_change_hook("ZoneChange")(
            str(uuid4()),
            Organization.objects.get(pk=self.org.pk).station_zone,
            zone,
            effective_at or timezone.now(),
            "The station moved.",
        )
        return schema.zone_change_hook("apply_zone_change")(str(self.org.pk), spec)

    def later(self, effective_at):
        return schema.zone_change_hook("later_revisions")(str(self.org.pk), CHICAGO, effective_at)

    def values(self, row):
        return {name: getattr(row, name) for name in SCHEDULE_FIELDS}

    def zone(self):
        return Organization.objects.get(pk=self.org.pk).station_zone


class ScheduleCommandTests(ScheduleCase):
    def test_each_kind_is_stored_and_read_back_equal(self):
        for revision, (kind, values) in enumerate(KINDS.items()):
            with self.subTest(kind):
                self.set(revision=revision, **values)
                row = self.rows()[-1]
                self.assertEqual(schedules.schedule_of(row), schedules.build_schedule(**values))
                self.assertEqual((row.revision, row.event, row.zone), (revision + 1, "SET", "UTC"))
                self.assertEqual(row.effective_at, row.recorded_at)
                self.assertEqual(str(row.asset_id), self.asset_id)

    def test_a_schedule_keeps_the_zone_it_was_written_in(self):
        Organization.objects.filter(pk=self.org.pk).update(station_zone="America/New_York")
        self.admin.refresh_from_db()
        self.set(effective_at=datetime(2027, 3, 14, 2, 30))  # noqa: DTZ001 (skipped that night)
        row = self.rows()[0]
        self.assertEqual(row.zone, "America/New_York")
        self.assertEqual(row.effective_at, datetime(2027, 3, 14, 7, tzinfo=UTC))
        due = schedules.next_due_times([row], timezone.now(), 1)[0]
        self.assertEqual(due.due_at, datetime(2027, 3, 14, 11, tzinfo=UTC))

    def test_the_first_due_time_is_at_or_after_the_moment_it_applies(self):
        self.set(effective_at=datetime(2030, 5, 1, 7))  # noqa: DTZ001 (a local time)
        due = schedules.next_due_times(self.rows(), timezone.now(), 2)
        self.assertEqual([d.due_at.day for d in due], [1, 2])

    def test_the_next_due_times_follow_the_revision_in_force(self):
        self.set()
        change = (timezone.now() + timedelta(days=3)).replace(hour=0, minute=0, second=0)
        change = change.replace(microsecond=0)
        self.set(revision=1, due_time=time(19), effective_at=change.replace(tzinfo=None))
        rows = self.rows()
        due = schedules.next_due_times(rows, change - timedelta(days=2), 4)
        self.assertEqual([d.due_at.hour for d in due], [7, 7, 19, 19])
        self.assertEqual(schedules.in_force(rows, change).revision, 2)
        self.assertEqual(schedules.in_force(rows, change - timedelta(microseconds=1)).revision, 1)
        self.end(revision=2, effective_at=(change + timedelta(days=1)).replace(tzinfo=None))
        due = schedules.next_due_times(self.rows(), change - timedelta(days=2), 9)
        self.assertEqual([d.due_at.hour for d in due], [7, 7, 19])

    def test_an_ended_schedule_owes_nothing_and_may_be_set_again(self):
        self.set()
        self.end(reason="  Not in use  ")
        ended = self.rows()[-1]
        self.assertEqual((ended.event, ended.reason, ended.repeat), ("ENDED", "Not in use", None))
        self.assertEqual(schedules.next_due_times(self.rows(), timezone.now(), 3), [])
        self.assertRefused("NO_CHECK_SCHEDULE", self.end, revision=2)
        self.set(revision=2)
        self.assertEqual([row.event for row in self.rows()], ["SET", "ENDED", "SET"])

    def test_values_that_the_rules_do_not_allow(self):
        for field, values in (
            ("repeat", {"repeat": "hourly"}),
            ("repeat", {"repeat": ["daily"]}),
            ("repeat", {"weekdays": 3}),
            ("weekdays", {"weekdays": [1]}),
            ("weekdays", {"repeat": "days_of_week"}),
            ("weekdays", {"repeat": "days_of_week", "weekdays": [7]}),
            ("weekdays", {"repeat": "days_of_week", "weekdays": ["1"]}),
            ("every", {"every": 2}),
            ("every", {"repeat": "days"}),
            ("every", {"repeat": "days", "every": 0}),
            ("every", {"repeat": "days", "every": 36_501}),
            ("every", {"repeat": "months", "every": 1_201}),
            ("every", {"repeat": "months", "every": 10**30}),
            ("first_date", {"first_date": "2027-01-01"}),
            ("first_date", {"first_date": date(1899, 12, 31)}),
            ("first_date", {"first_date": date(2200, 1, 1)}),
            ("due_time", {"due_time": time(7, 0, 1)}),
            ("due_time", {"due_time": None}),
            ("window_seconds", {"window_seconds": -1}),
            ("grace_seconds", {"grace_seconds": True}),
        ):
            with self.subTest(field, **values):
                self.assertRefused("INVALID_CHECK_SCHEDULE", self.set, field=field, **values)
        for moment in ("2027-01-01T07:00", timezone.now(), datetime(2200, 1, 1)):  # noqa: DTZ001
            with self.subTest(moment):
                self.assertRefused(
                    "INVALID_EFFECTIVE_TIME", self.set, field="effective_at", effective_at=moment
                )

    def test_a_grace_that_would_reach_the_next_window_is_refused(self):
        self.assertRefused("SCHEDULE_OVERLAP", self.set, field="overlap", grace_seconds=DAY - HOUR)
        self.set(grace_seconds=DAY - HOUR - 60)

    def test_a_change_never_applies_earlier(self):
        now = timezone.now().replace(tzinfo=None)
        past = {"field": "effective_at", "effective_at": now - timedelta(minutes=1)}
        self.assertRefused("EFFECTIVE_TIME_IN_PAST", self.set, **past)
        self.set(effective_at=now + timedelta(days=7))
        for effective_at in (None, now + timedelta(days=6), now + timedelta(days=7)):
            with self.subTest(effective_at):
                blocked = {"revision": 1, "field": "effective_at", "effective_at": effective_at}
                self.assertRefused(
                    "SCHEDULED_CHANGE_BLOCKS_EARLIER", self.set, due_time=time(8), **blocked
                )
                self.assertRefused("SCHEDULED_CHANGE_BLOCKS_EARLIER", self.end, **blocked)
        self.set(revision=1, due_time=time(8), effective_at=now + timedelta(days=8))

    def test_a_change_needs_the_revision_that_the_person_saw(self):
        self.set()
        self.assertRefused("STALE_CHECK_SCHEDULE", self.set, revision=0, due_time=time(8))
        self.assertRefused("STALE_CHECK_SCHEDULE", self.end, revision=2)
        for revision in (-1, "1", None, True):
            with self.subTest(revision):
                self.assertRefused("INVALID_SCHEDULE_REVISION", self.set, revision=revision)

    def test_the_same_schedule_again_is_no_change(self):
        self.set(**KINDS["chosen days"])
        same = {**KINDS["chosen days"], "weekdays": [6, 0, 3]}
        self.assertRefused("NO_CHANGE", self.set, revision=1, **same)

    def test_an_end_needs_a_reason(self):
        self.set()
        for reason in ("", "  ", None, "x" * 2_001, "a\x00b"):
            with self.subTest(reason):
                self.assertRefused("INVALID_REASON", self.end, field="reason", reason=reason)

    def test_a_repeated_operation_adds_nothing(self):
        # Its first window is years away. While one is open, the first request also confirms the
        # effect on what is owed, and the second, made after it, would not be the same request.
        same = {"operation_id": str(uuid4()), "first_date": date(2099, 1, 1)}
        first, again = self.set(**same), self.set(**same)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body, first.body)
        self.assertFalse(again.operation_reused)
        self.assertTrue(self.set(**same, due_time=time(9)).operation_reused)
        self.assertEqual(len(self.rows()), 1)

    def test_only_manage_checks_may_change_it(self):
        self.set()
        # With the starting grants a crew member may check equipment and not set it up (MAZ-2).
        for change in (self.set, self.end):
            with self.subTest(change.__name__), self.assertRaises(CommandDenied):
                change(user=self.crew, revision=1)
        self.assertEqual(
            AuditEvent.objects.filter(organization=self.org, outcome="DENIED").count(), 2
        )
        self.assertEqual(len(self.rows()), 1)

    def test_nothing_changes_while_closed_or_without_the_module(self):
        with open_equipment_checks(False), self.assertRaises(CommandDenied):
            self.set()
        with (
            test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)),
            test_agency_modules({INVENTORY}),
            self.assertRaises(CommandDenied),
        ):
            self.set()
        self.assertEqual(self.rows(), [])

    def test_a_reference_to_something_else_is_refused(self):
        other_asset = self.new_asset("PUMP-1", "Suction pump 1")
        other_checklist = self.publish(other_asset)
        unknown = str(uuid4())
        for code, values in (
            ("INVALID_CHECKLIST_REFERENCE", {"asset_id": "monitor"}),
            ("INVALID_CHECKLIST_REFERENCE", {"checklist_id": None}),
            ("ASSET_NOT_FOUND", {"asset_id": unknown}),
            ("CHECKLIST_ENDED_OR_CHANGED", {"checklist_id": unknown}),
            ("CHECKLIST_ENDED_OR_CHANGED", {"checklist_id": other_checklist}),
        ):
            with self.subTest(code, **values):
                self.assertRefused(code, self.set, **values)

    def test_another_agencys_asset_is_not_found(self):
        other_org, other_user = other_agency()
        with test_agency_modules({EQUIPMENT_MAINTENANCE}, agency_id=str(other_org.pk)):
            bootstrap_maintenance_access(str(other_org.pk), EQUIPMENT_MAINTENANCE)
            asset_id = self.new_asset("OTHER-1", "Other agency's monitor", other_user)
            checklist_id = self.publish(asset_id, other_user)
        self.assertRefused(
            "ASSET_NOT_FOUND", self.set, asset_id=asset_id, checklist_id=checklist_id
        )
        receipt = self.receipt("EQUIPMENT_CHECK_SCHEDULE_SET")
        with self.assertRaises(IntegrityError):
            self.insert(receipt, checklist_id=checklist_id, asset_id=asset_id)

    def test_a_retired_asset_and_an_ended_checklist_take_no_change(self):
        self.set()
        self.run_as(
            self.admin,
            assets.retire_equipment_asset,
            asset_id=self.asset_id,
            revision=1,
            reason="Broken",
        )
        self.assertRefused("ASSET_RETIRED", self.set, revision=1, due_time=time(8))
        self.assertRefused("ASSET_RETIRED", self.end)
        self.run_as(
            self.admin,
            checklist_commands.end_checklist,
            asset_id=self.asset_id,
            checklist_id=self.checklist_id,
            reason="Replaced",
        )
        self.run_as(
            self.admin,
            assets.restore_equipment_asset,
            asset_id=self.asset_id,
            revision=2,
            reason="Repaired",
        )
        self.assertRefused("CHECKLIST_ENDED_OR_CHANGED", self.set, revision=1, due_time=time(8))
        with self.assertRaisesRegex(DatabaseError, "takes no schedule"):
            self.insert(
                self.receipt("EQUIPMENT_CHECK_SCHEDULE_SET"),
                revision=2,
                prior_id=self.rows()[0].id,
                effective_at=timezone.now() + timedelta(days=1),
            )

    def test_two_changes_at_once_leave_one(self):
        self.set()
        ready = Barrier(2)

        def change(hour):
            try:
                ready.wait(timeout=20)
                self.set(revision=1, due_time=time(hour))
                return "SET"
            except CommandRefused as refusal:
                return refusal.reason_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(copy_context().run, change, hour) for hour in (8, 9)]
            outcomes = sorted(job.result(timeout=60) for job in jobs)
        self.assertEqual(outcomes, ["SET", "STALE_CHECK_SCHEDULE"])
        self.assertEqual(len(self.rows()), 2)

    def test_the_audit_names_both_schedules(self):
        self.set()
        self.end()
        event = AuditEvent.objects.get(
            organization=self.org, action="EQUIPMENT_CHECK_SCHEDULE_END", outcome="SUCCEEDED"
        )
        before, after = event.prior_snapshot["values"], event.new_snapshot["values"]
        self.assertEqual((before["repeat"], before["due_time"]), ("daily", "07:00:00"))
        self.assertEqual((after["event"], after["revision"]), ("ENDED", 2))

    # The database's own rules

    def receipt(self, command_type):
        """A receipt of this command, made by writing a schedule for another asset."""
        found = CommandReceipt.objects.filter(organization=self.org, command_type=command_type)
        if not found.exists():
            asset_id = self.new_asset(f"SPARE-{uuid4().hex[:6]}", "Spare monitor")
            spare = {"asset_id": asset_id, "checklist_id": self.publish(asset_id)}
            self.set(**spare)
            if command_type == "EQUIPMENT_CHECK_SCHEDULE_END":
                self.end(**spare)
        return found.latest("recorded_at")

    def insert(self, receipt, **values):
        columns = schedules.schedule_columns(schedules.build_schedule(**DAILY), "UTC")
        return EquipmentCheckSchedule.objects.create(
            **{
                "organization": self.org,
                "asset_id": self.asset_id,
                "checklist_id": self.checklist_id,
                "revision": 1,
                "event": "SET",
                "effective_at": receipt.recorded_at,
                "recorded_at": receipt.recorded_at,
                "command": receipt,
                "actor_user": self.admin,
                **columns,
                **values,
            }
        )

    def test_the_database_keeps_the_order_and_the_attribution(self):
        receipt = self.receipt("EQUIPMENT_CHECK_SCHEDULE_SET")
        end_receipt = self.receipt("EQUIPMENT_CHECK_SCHEDULE_END")
        nothing = dict.fromkeys(schedules.SCHEDULE_FIELDS)
        later = receipt.recorded_at + timedelta(days=1)
        spare = EquipmentCheckSchedule.objects.exclude(asset_id=self.asset_id).first()
        for name, given, values in (
            ("a first revision that is not 1", receipt, {"revision": 2, "prior_id": spare.id}),
            ("a first revision with one before it", receipt, {"prior_id": spare.id}),
            ("the receipt of the other command", end_receipt, {}),
            ("another time than the receipt's", receipt, {"recorded_at": later}),
            ("another person than the receipt's", receipt, {"actor_user": self.crew}),
            ("a time before it was recorded", receipt, {"effective_at": later - timedelta(2)}),
            ("another asset than the checklist's", receipt, {"asset_id": spare.asset_id}),
            ("an end of nothing", end_receipt, {"event": "ENDED", "reason": "x", **nothing}),
        ):
            with self.subTest(name), self.assertRaises(DatabaseError):
                self.insert(given, **values)
        self.set()
        first = self.rows()[0]
        following = {"revision": 2, "prior_id": first.id, "effective_at": later}
        for name, values in (
            ("another checklist's revision before it", {"prior_id": spare.id}),
            ("the same time as the one before", {"effective_at": first.effective_at}),
            ("a revision left out", {"revision": 3}),
        ):
            with self.subTest(name), self.assertRaises(DatabaseError):
                self.insert(receipt, **{**following, **values})
        self.insert(receipt, **following)

    def test_the_database_keeps_each_kind_to_its_own_columns(self):
        receipt = self.receipt("EQUIPMENT_CHECK_SCHEDULE_SET")
        for values in (
            {"repeat": None},
            {"repeat": "hourly"},
            {"event": "PAUSED"},
            {"first_date": None},
            {"first_date": date(1899, 12, 31)},
            {"due_time": None},
            {"window_seconds": None},
            {"grace_seconds": None},
            {"grace_seconds": 2_147_483_648},
            {"zone": None},
            {"reason": "A set schedule has none"},
            {"weekdays": 1},
            {"every": 1},
            {"repeat": "days_of_week"},
            {"repeat": "days_of_week", "weekdays": 0},
            {"repeat": "days_of_week", "weekdays": 128},
            {"repeat": "days_of_week", "weekdays": 1, "every": 1},
            {"repeat": "days"},
            {"repeat": "days", "every": 0},
            {"repeat": "days", "every": 36_501},
            {"repeat": "months"},
            {"repeat": "months", "every": 1_201},
            {"repeat": "months", "every": 1, "weekdays": 1},
        ):
            with self.subTest(**values), self.assertRaises(DatabaseError):
                self.insert(receipt, **values)
        self.set()
        end = {
            **dict.fromkeys(schedules.SCHEDULE_FIELDS),
            "event": "ENDED",
            "revision": 2,
            "prior_id": self.rows()[0].id,
            "effective_at": timezone.now() + timedelta(days=1),
        }
        receipt = self.receipt("EQUIPMENT_CHECK_SCHEDULE_END")
        for values in ({"reason": None}, {"reason": " "}, {"reason": "x", "zone": "UTC"}):
            with self.subTest(**values), self.assertRaises(DatabaseError):
                self.insert(receipt, **{**end, **values})
        self.insert(receipt, **end, reason="Stored away")

    def test_a_revision_is_never_changed_or_deleted(self):
        self.set()
        rows = EquipmentCheckSchedule.objects.filter(pk=self.rows()[0].pk)
        with self.assertRaisesRegex(DatabaseError, "append-only"):
            rows.update(due_time=time(8))
        with self.assertRaisesRegex(DatabaseError, "append-only"):
            rows.delete()

    def test_the_migration_is_not_reversed_over_schedules(self):
        self.set()
        guard = importlib.import_module(
            "cya.equipment_maintenance.migrations.0004_check_schedule_rules"
        ).refuse_reverse_with_rows
        apps = importlib.import_module("django.apps").apps
        with self.assertRaisesRegex(RuntimeError, "cannot reverse equipment check schedules"):
            guard(apps, SimpleNamespace(connection=connection))
        with patch.object(EquipmentCheckSchedule, "objects") as objects:
            objects.using.return_value.exists.return_value = False
            guard(apps, SimpleNamespace(connection=connection))
