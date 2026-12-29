"""A change of the agency's time zone and its assets' check schedules (SPEC EQC-8, TIME-5).

Core's zone change is asked through its hooks, as cya.routing.zone_changes asks it (issue #839).
"""

from datetime import UTC, date, datetime, time, timedelta
from io import StringIO
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent, CommandReceipt
from cya.equipment_maintenance import checklist_commands, schedules
from cya.equipment_maintenance.models import SCHEDULE_FIELDS, EquipmentCheckSchedule
from cya.equipment_maintenance.tests import test_schedule_pages
from cya.equipment_maintenance.tests.test_schedules import CHICAGO, DAILY, KINDS, ZoneScheduleCase
from cya.maintenance import assets
from cya.routing import schema, zone_changes
from cya.routing.context import ROUTING_ALIAS, selected
from cya.routing.models import Agency
from cya.routing.modules import INVENTORY, test_agency_modules
from tools.command_identity import worker_operation_id

COMMAND = "SCHEDULE_ZONE_CHANGE"
SERVICE = "operator.zone_change"


class ZoneChangeTests(ZoneScheduleCase):
    def test_every_kind_keeps_its_local_values_in_the_new_zone(self):
        checklists = {}
        for number, (kind, values) in enumerate(KINDS.items()):
            asset = self.new_asset(f"PUMP-{number}", f"Pump {number}")
            checklists[kind] = self.publish(asset)
            self.set(asset_id=asset, checklist_id=checklists[kind], **values)
        at = timezone.now()
        result = self.change(effective_at=at)
        self.assertEqual(result.body["equipment_check_schedules"], len(KINDS))
        self.assertEqual(self.zone(), CHICAGO)
        receipt = CommandReceipt.objects.get(command_type=COMMAND)
        for kind, checklist in checklists.items():
            with self.subTest(kind):
                first, second = schedules.revisions(str(self.org.pk), checklist)
                self.assertEqual(self.values(second), {**self.values(first), "zone": CHICAGO})
                self.assertEqual(
                    (second.revision, second.prior_id, second.event, second.effective_at),
                    (2, first.pk, "SET", at),
                )
                self.assertEqual((second.command_id, second.actor_user), (receipt.pk, None))
                self.assertEqual(second.recorded_at, receipt.recorded_at)
        audited = AuditEvent.objects.get(command=receipt).new_snapshot["values"]
        self.assertEqual(
            audited["equipment_check_schedules"],
            {"count": len(KINDS), "revisions": {str(pk): 2 for pk in checklists.values()}},
        )

    def test_due_times_keep_the_local_time_on_both_sides_of_the_change(self):
        """AC-75(7)."""
        self.set()
        at = timezone.now() + timedelta(days=2)
        self.change(effective_at=at)
        due = [d.due_at for d in schedules.next_due_times(self.rows(), self.now, 6)]
        self.assertTrue(all(d.time() == time(7) for d in due if d < at))
        after = [d.astimezone(ZoneInfo(CHICAGO)) for d in due if d >= at]
        self.assertTrue(after)
        self.assertEqual({d.time() for d in after}, {time(7)})

    def test_what_has_ended_or_was_never_set_gets_nothing(self):
        never = self.new_asset("PUMP-1", "Pump 1")
        self.publish(never)
        ended = self.new_asset("PUMP-2", "Pump 2")
        old = self.publish(ended)
        self.set(asset_id=ended, checklist_id=old)
        self.run_as(
            self.admin,
            checklist_commands.end_checklist,
            asset_id=ended,
            checklist_id=old,
            reason="Replaced",
        )
        self.set()
        self.end()
        self.assertEqual(self.change().body["equipment_check_schedules"], 0)
        self.assertEqual(EquipmentCheckSchedule.objects.count(), 3)

    def test_a_retired_asset_and_an_agency_without_the_module_are_changed_too(self):
        """When the asset or the module is back, its schedule applies again (EQC-13, EQC-17)."""
        self.set()
        self.run_as(
            self.admin,
            assets.retire_equipment_asset,
            asset_id=self.asset_id,
            revision=1,
            reason="Broken",
        )
        with test_agency_modules({INVENTORY}, agency_id=str(self.org.pk)):
            with test_agency_modules({INVENTORY}):
                self.assertEqual(self.change().body["equipment_check_schedules"], 1)
        self.assertEqual(self.rows()[-1].zone, CHICAGO)

    def test_a_revision_at_or_after_the_instant_keeps_the_change_from_applying(self):
        self.set()
        name = f"check schedule of asset {self.asset_id}"
        first = self.rows()[0].effective_at
        self.assertEqual(self.later(first), [name])
        self.assertEqual(self.later(first + timedelta(microseconds=1)), [])
        self.end(effective_at=datetime(2030, 1, 1, 12))
        self.assertEqual(self.later(timezone.now()), [name])
        with self.assertRaises(CommandRefused) as caught:
            self.change()
        self.assertEqual(caught.exception.reason_code, "SCHEDULE_REVISION_LATER")
        self.assertEqual((self.zone(), len(self.rows())), ("UTC", 2))

    def test_a_change_applied_late_takes_effect_at_its_own_instant(self):
        self.set()
        at = self.rows()[0].effective_at + timedelta(microseconds=1)
        self.change(effective_at=at)
        latest = self.rows()[-1]
        self.assertEqual(latest.effective_at, at)
        self.assertLess(latest.effective_at, latest.recorded_at)

    def test_a_form_from_before_the_change_is_stale_and_the_next_change_works(self):
        self.set()
        self.change()
        self.assertRefused("STALE_CHECK_SCHEDULE", self.set, revision=1, due_time=time(9))
        self.set(revision=2, due_time=time(9))
        self.assertEqual((self.rows()[-1].zone, self.rows()[-1].revision), (CHICAGO, 3))
        self.change(zone="UTC")
        self.assertEqual([row.zone for row in self.rows()], ["UTC", CHICAGO, CHICAGO, "UTC"])

    # The database

    def receipt(self, service=SERVICE):
        key = f'["{uuid4()}"]'
        with transaction.atomic():
            return append_receipt(
                organization=self.org,
                operation_id=str(worker_operation_id(str(self.org.pk), service, COMMAND, key)),
                service_identity=service,
                job_key=key,
                command_type=COMMAND,
                request_digest="0" * 64,
                response_status=200,
                response_body={},
                correlation_id=str(uuid4()),
            )

    def row(self, receipt, **values):
        last = self.rows()[-1]
        return EquipmentCheckSchedule(
            **{
                "organization_id": str(self.org.pk),
                "checklist_id": last.checklist_id,
                "asset_id": last.asset_id,
                "revision": last.revision + 1,
                "prior_id": last.pk,
                "event": "SET",
                "effective_at": receipt.recorded_at,
                "recorded_at": receipt.recorded_at,
                "command": receipt,
                **self.values(last),
                **values,
            }
        )

    def test_the_database_takes_only_this_commands_copy_in_the_agencys_zone(self):
        self.set(**KINDS["days"])
        Organization.objects.filter(pk=self.org.pk).update(station_zone=CHICAGO)
        receipt, other = self.receipt(), self.receipt("operator.schedules")
        own = {"zone": CHICAGO}
        for message, row in (
            ("receipt attribution mismatch", self.row(other, **own)),
            ("receipt attribution mismatch", self.row(receipt, **own, actor_user=self.admin)),
            ("zone change mismatch", self.row(receipt)),
            ("zone change mismatch", self.row(receipt, **own, due_time=time(8))),
            ("zone change mismatch", self.row(receipt, **own, every=11)),
            ("zone change mismatch", self.row(receipt, **own, first_date=date(2026, 1, 2))),
            ("zone change mismatch", self.row(receipt, **own, window_seconds=60)),
            ("zone change mismatch", self.row(receipt, **own, grace_seconds=60)),
        ):
            with (
                self.subTest(message, row=self.values(row)),
                self.assertRaisesMessage(DatabaseError, message),
                transaction.atomic(),
            ):
                row.save(force_insert=True)
        ended = {name: None for name in SCHEDULE_FIELDS}
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.row(receipt, **ended, event="ENDED", reason="x").save(force_insert=True)
        self.row(receipt, **own).save(force_insert=True)
        self.assertEqual(len(self.rows()), 2)

    def test_a_users_revision_still_never_takes_effect_before_it_was_recorded(self):
        self.set()
        receipt = CommandReceipt.objects.get(command_type="EQUIPMENT_CHECK_SCHEDULE_SET")
        row = self.row(
            receipt,
            actor_user=self.admin,
            effective_at=receipt.recorded_at + timedelta(microseconds=1),
            recorded_at=receipt.recorded_at + timedelta(microseconds=2),
        )
        with self.assertRaises((IntegrityError, DatabaseError)), transaction.atomic():
            row.save(force_insert=True)


class ZoneHistoryPageTests(ZoneScheduleCase):
    request = test_schedule_pages.SchedulePageTests.request
    page = test_schedule_pages.SchedulePageTests.page

    def test_the_history_says_that_the_zone_changed(self):
        self.set()
        self.assertNotContains(self.page(), "time zone became")
        self.change()
        self.org.refresh_from_db()
        page = self.page()
        self.assertContains(page, "time zone became America/Chicago", count=1)
        self.assertContains(page, "Every day at 07:00", count=2)


class OperatorTests(ZoneScheduleCase):
    """The operator's command, with the agency's routing entry."""

    databases = {"default", ROUTING_ALIAS}

    def make_org(self):
        self.agency = selected()
        return Organization.objects.create(
            id=self.agency.agency_id, name="Sample Agency", station_zone="UTC"
        )

    def setUp(self):
        super().setUp()
        Agency.objects.using(ROUTING_ALIAS).create(
            id=self.agency.agency_id,
            name="Sample Agency",
            database_name=self.agency.database_name,
            applied_migrations=schema.database_migrations(),
            station_zone="UTC",
        )

    def dry_run(self, effective_at="now"):
        out = StringIO()
        call_command(
            "change_agency_zone",
            agency=self.agency.agency_id,
            zone=CHICAGO,
            effective_at=effective_at,
            reason="The station moved.",
            dry_run=True,
            stdout=out,
        )
        return out.getvalue()

    def test_the_dry_run_names_each_schedule_and_writes_nothing(self):
        self.set(**DAILY)
        shown = self.dry_run()
        self.assertIn(
            f"revision: asset {self.asset_id} check schedule revision 2: Every day at 07:00, "
            "first date 2026-01-01, on time from 1 hour before to 1 hour after, in "
            "America/Chicago",
            shown,
        )
        self.assertIn("1 revision(s), 0 obligation(s)", shown)
        self.assertEqual((self.zone(), len(self.rows())), ("UTC", 1))

    def test_a_later_revision_is_refused_by_name_and_many_are_shortened(self):
        self.set(effective_at=datetime(2030, 1, 1, 12))
        with self.assertRaisesMessage(CommandError, f"check schedule of asset {self.asset_id}"):
            self.dry_run(datetime(2029, 1, 1, tzinfo=UTC).isoformat())
        names = [f"slot {number}" for number in range(zone_changes.LATER_SHOWN + 3)]
        self.assertTrue(zone_changes._later_text(names).endswith("slot 19 and 3 more"))
