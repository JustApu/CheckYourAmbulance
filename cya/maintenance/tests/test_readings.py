"""Readings entered in Vehicle maintenance (SPEC 19.0.0 MTR-1 to MTR-3, AC-59(6), (8), (9))."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.utils import timezone

from cya.checks.commands import CheckError
from cya.core.audit_commands import CommandDenied
from cya.core.models import CommandReceipt
from cya.maintenance import readings
from cya.maintenance.tests.test_rules import RuleCase
from cya.maintenance.vehicles import ReadingRefused, latest_readings
from cya.odometer import corrections
from cya.odometer.models import (
    EngineHoursEntry,
    OdometerEntry,
    OdometerObligationLink,
    ReadingEvent,
)
from cya.routing.modules import VEHICLE_CHECKS, VEHICLE_MAINTENANCE, test_agency_modules

MI = "mi"


def day(month, number, hour=12):
    return datetime(2026, month, number, hour, tzinfo=UTC)


class ReadingCase(RuleCase):
    """The clock is moved by ``at``; every command and receipt then carries that instant."""

    def at(self, moment):
        clock = patch("django.utils.timezone.now", return_value=moment)
        clock.start()
        self.addCleanup(clock.stop)

    def record(self, value=None, taken_at=None, *, hours=None, vehicle=None, actor=None, **more):
        given = {}
        if value is not None:
            given["odometer"] = (Decimal(value), more.pop("unit", MI))
        if hours is not None:
            given["hours"] = Decimal(hours)
        return self.do(
            readings.record_readings,
            actor=actor,
            vehicle_id=str((vehicle or self.medic1).pk),
            readings=given,
            taken_at=taken_at,
            **more,
        )["entries"]

    def replace(self, root_id, value, taken_at, *, actor=None, reason="Wrong day", **more):
        return self.do(
            readings.replace_readings,
            actor=actor,
            vehicle_id=str((more.pop("vehicle", None) or self.medic1).pk),
            replacing={"odometer": root_id},
            readings={"odometer": (Decimal(value), MI)},
            taken_at=taken_at,
            reason=reason,
            **more,
        )["entries"]

    def correct(self, root_id, value, *, tip=None, actor=None, kind="odometer", **more):
        return self.do(
            readings.correct_reading,
            actor=actor,
            vehicle_id=str(self.medic1.pk),
            kind=kind,
            reading_id=root_id,
            expected_tip_id=tip or root_id,
            value=Decimal(value),
            reason=more.pop("reason", "Misread"),
            **more,
        )["entries"]

    def refuses(self, code, call, *args, field=None, detail=None, **values):
        before = CommandReceipt.objects.count(), OdometerEntry.objects.count()
        with self.assertRaises(ReadingRefused) as caught:
            call(*args, **values)
        self.assertEqual(caught.exception.reason_code, code)
        if field is not None:
            self.assertEqual(caught.exception.field, field)
        if detail is not None:
            self.assertEqual(caught.exception.detail, detail)
        self.assertEqual((CommandReceipt.objects.count(), OdometerEntry.objects.count()), before)

    def receipt(self, command_type):
        now = CommandReceipt.objects.latest("recorded_at")
        return CommandReceipt.objects.create(
            organization=self.org,
            operation_id=str(uuid4()),
            command_type=command_type,
            request_digest=now.request_digest,
            result_schema_version=1,
            actor_user=self.officer,
            correlation_id=str(uuid4()),
            response_status=201,
            response_body={},
            recorded_at=timezone.now(),
        )

    def latest(self, kind="odometer"):
        found = latest_readings(str(self.org.pk), [str(self.medic1.pk)])[str(self.medic1.pk)]
        return found[kind].value


class RecordTests(ReadingCase):
    def live_february_and_march(self):
        self.at(day(2, 1))
        self.reading(self.medic1, 42500)
        self.at(day(3, 1))
        self.reading(self.medic1, 43500)
        self.at(day(3, 5))

    def test_a_past_reading_takes_its_place_between_the_live_ones(self):
        """AC-59(8)."""
        self.live_february_and_march()
        entry = OdometerEntry.objects.get(pk=self.record(43000, day(2, 10))["odometer"])
        self.assertEqual((entry.performed_at, entry.recorded_at), (day(2, 10), day(3, 5)))
        self.assertEqual(entry.prior_entry.value, 42500)
        self.assertFalse(entry.anomaly_confirmed)
        self.assertEqual(self.latest(), 43500)
        self.assertFalse(OdometerObligationLink.objects.exists())

    def test_a_past_reading_above_the_next_one_needs_confirmation(self):
        """AC-59(8)."""
        self.live_february_and_march()
        self.refuses(
            "ANOMALY_CONFIRMATION_REQUIRED",
            self.record,
            43600,
            day(2, 10),
            field="odometer",
            # 1,100 miles above the one before, too.
            detail=("JUMP", "HIGHER_THAN_NEXT"),
        )
        entry = self.record(43600, day(2, 10), confirm=("odometer",))["odometer"]
        self.assertTrue(OdometerEntry.objects.get(pk=entry).anomaly_confirmed)
        self.assertEqual(self.latest(), 43500)

    def test_a_wrong_time_is_replaced_by_its_author(self):
        """AC-59(9)."""
        self.live_february_and_march()
        first = self.record(43000, day(2, 10))["odometer"]
        self.at(day(3, 6))
        self.refuses(
            "ANOMALY_CONFIRMATION_REQUIRED",
            self.replace,
            first,
            43000,
            day(1, 20),
            detail=("HIGHER_THAN_NEXT",),
        )
        second = self.replace(first, 43000, day(1, 20), confirm=("odometer",))["odometer"]
        old, new = (OdometerEntry.objects.get(pk=pk) for pk in (first, second))
        self.assertEqual((old.performed_at, old.value), (day(2, 10), 43000))
        self.assertEqual((new.performed_at, new.replaces_entry_id), (day(1, 20), old.pk))
        self.assertIsNone(new.prior_entry)
        event = ReadingEvent.objects.get()
        self.assertEqual(
            (event.event_type, str(event.root_odometer_id), str(event.replacement_odometer_id)),
            ("REPLACEMENT", first, second),
        )
        self.assertEqual((event.explanation, event.recorded_at), ("Wrong day", day(3, 6)))
        self.assertEqual(self.latest(), 43500)
        # The replaced reading is history: nothing more can happen to it.
        for call, args in (
            (self.replace, (first, 43000, day(1, 21))),
            (self.correct, (first, 43001)),
        ):
            self.refuses("READING_NOT_EFFECTIVE", call, *args)

    def test_the_replaced_reading_is_no_neighbor_of_the_new_one(self):
        self.at(day(3, 5))
        first = self.record(90000, day(3, 1))["odometer"]
        # Against 90,000 miles, 41,000 would be lower; that reading is the one it replaces.
        second = self.replace(first, 41000, day(3, 2))["odometer"]
        entry = OdometerEntry.objects.get(pk=second)
        self.assertEqual((entry.prior_entry, entry.anomaly_confirmed), (None, False))
        self.assertEqual(self.latest(), 41000)

    def test_a_correction_changes_the_value_and_nothing_else(self):
        self.live_february_and_march()
        first = self.record(43000, day(2, 10))["odometer"]
        self.at(day(3, 6))
        self.refuses("ANOMALY_CONFIRMATION_REQUIRED", self.correct, first, 43600)
        second = self.correct(first, 43100)["odometer"]
        entry = OdometerEntry.objects.get(pk=second)
        self.assertEqual(
            (str(entry.root_entry_id), entry.performed_at, entry.value),
            (first, day(2, 10), 43100),
        )
        self.assertEqual(self.latest(), 43500)
        self.refuses("READING_CHANGED", self.correct, first, 43200)
        self.correct(first, 43200, tip=second)

    def test_a_reading_on_its_own_was_taken_now(self):
        self.at(day(3, 5))
        entries = self.record(41000, hours=900)
        rows = (
            OdometerEntry.objects.get(pk=entries["odometer"]),
            EngineHoursEntry.objects.get(pk=entries["hours"]),
        )
        for row in rows:
            self.assertEqual((row.performed_at, row.recorded_at), (day(3, 5), day(3, 5)))
            self.assertEqual((row.actor_user, row.paper_entry_batch), (self.officer, None))
        self.assertEqual(self.latest("hours"), 900)

    def test_odometer_and_hours_are_replaced_together_or_not_at_all(self):
        self.at(day(3, 5))
        first = self.record(41000, day(3, 1), hours=900)
        values = {
            "vehicle_id": str(self.medic1.pk),
            "readings": {"odometer": (Decimal(41000), MI), "hours": Decimal(900)},
            "taken_at": day(2, 1),
            "reason": "Wrong month",
        }
        other = self.record(hours=950)["hours"]
        self.correct(other, 960, kind="hours")
        with self.assertRaises(ReadingRefused):
            self.do(
                readings.replace_readings,
                replacing={"odometer": first["odometer"], "hours": str(uuid4())},
                **values,
            )
        self.assertFalse(OdometerEntry.objects.filter(replaces_entry__isnull=False).exists())
        self.do(readings.replace_readings, replacing=first, **values)
        for model, kind in ((OdometerEntry, "odometer"), (EngineHoursEntry, "hours")):
            row = model.objects.get(replaces_entry=first[kind])
            self.assertEqual(row.performed_at, day(2, 1))

    def test_a_repeated_operation_writes_once(self):
        self.at(day(3, 5))
        context = self.context(self.officer)
        values = {"vehicle_id": str(self.medic1.pk), "readings": {"odometer": (Decimal(1), MI)}}
        one = readings.record_readings(**values, **context)
        context["request_attempt_id"] = str(uuid4())
        two = readings.record_readings(**values, **context)
        self.assertEqual((one.body, two.replayed), (two.body, True))
        self.assertEqual(OdometerEntry.objects.count(), 1)


class RefusalTests(ReadingCase):
    def setUp(self):
        super().setUp()
        self.at(day(3, 5))

    def test_wrong_input_names_its_field(self):
        now = day(3, 5)
        for code, field, values in (
            ("TAKEN_IN_FUTURE", "taken_at", {"value": 1, "taken_at": now + timedelta(seconds=1)}),
            ("INVALID_TIME", "taken_at", {"value": 1, "taken_at": datetime(2026, 3, 1)}),  # noqa: DTZ001
            ("INVALID_TIME", "taken_at", {"value": 1, "taken_at": "2026-03-01"}),
            (
                "INVALID_TIME",
                "taken_at",
                {"value": 1, "taken_at": datetime(1899, 1, 1, tzinfo=UTC)},
            ),
            ("INVALID_READING", "odometer", {"value": "1.25"}),
            ("INVALID_READING", "odometer", {"value": -1}),
            ("INVALID_READING", "odometer", {"value": 1, "unit": "ft"}),
            ("INVALID_READING", "hours", {"hours": 10_000_000}),
            ("INVALID_READING", None, {}),
            ("INVALID_READING", "confirm", {"value": 1, "confirm": ("speed",)}),
            ("INVALID_READING", "confirm", {"value": 1, "confirm": "odometer"}),
        ):
            with self.subTest(code=code, field=field, values=str(values)):
                self.refuses(code, self.record, field=field, **values)
        root = self.record(41000)["odometer"]
        self.refuses("REASON_REQUIRED", self.replace, root, 1, now, reason=" ")
        self.refuses("REASON_REQUIRED", self.correct, root, 1, reason=None)

    def test_the_vehicle_keeps_its_unit(self):
        self.record(41000)
        self.refuses("UNIT_MISMATCH", self.record, 41000, unit="km", detail="mi")

    def test_only_record_work_may_write_and_only_the_author_may_change(self):
        root = self.record(41000)["odometer"]
        for call, args in (
            (self.record, (41000,)),
            (self.correct, (root, 41001)),
            (self.replace, (root, 41000, day(3, 1))),
        ):
            with self.assertRaises(CommandDenied):
                call(*args, actor=self.crew)
        # The administrator may record work, but did not write this one.
        for call, args in (
            (self.correct, (root, 41001)),
            (self.replace, (root, 41000, day(3, 1))),
        ):
            self.refuses("READING_NOT_YOURS", call, *args, actor=self.admin)

    def test_live_readings_keep_their_own_rules(self):
        self.grant(self.officer, "CREW")
        live = str(self.reading(self.medic1, 41000, actor=self.officer).body["entry_id"])
        for call, args in (
            (self.replace, (live, 41000, day(3, 1))),
            (self.correct, (live, 41001)),
        ):
            self.refuses("READING_NOT_FROM_MAINTENANCE", call, *args)

    def test_the_inspection_correction_page_is_no_way_around(self):
        self.grant(self.officer, "CREW")
        root = self.record(41000)["odometer"]
        modules = {VEHICLE_CHECKS, VEHICLE_MAINTENANCE}
        with (
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=str(self.org.pk)),
            self.assertRaises(CheckError) as caught,
        ):
            corrections.correct_reading(
                kind="odometer",
                reading_id=root,
                expected_tip_entry_id=root,
                value="41001",
                explanation="Misread",
                **self.context(self.officer),
            )
        self.assertEqual(caught.exception.code, "NOT_AN_INSPECTION_READING")

    def test_an_administrator_may_invalidate_one_but_not_once_it_was_replaced(self):
        def invalidate(root, actor=None, reason="Wrong vehicle"):
            return self.do(
                readings.invalidate_reading,
                actor=actor or self.admin,
                vehicle_id=str(self.medic1.pk),
                kind="odometer",
                reading_id=root,
                reason=reason,
            )

        first = self.record(41000, day(3, 1))["odometer"]
        second = self.replace(first, 41000, day(3, 2))["odometer"]
        self.refuses("READING_NOT_EFFECTIVE", invalidate, first)
        self.refuses("REASON_REQUIRED", invalidate, second, reason="")
        with self.assertRaises(CommandDenied):
            invalidate(second, actor=self.officer)
        own = self.record(41000, actor=self.admin)["odometer"]
        self.refuses("READING_IS_YOURS", invalidate, own)
        live = str(self.reading(self.medic2, 5).body["entry_id"])
        self.refuses("READING_NOT_FOUND", invalidate, live)
        invalidate(second)
        event = ReadingEvent.objects.get(event_type="INVALIDATION")
        self.assertEqual((event.actor_user, event.explanation), (self.admin, "Wrong vehicle"))
        self.refuses("READING_NOT_EFFECTIVE", self.correct, second, 41001)
        # Neither value comes back.
        found = latest_readings(str(self.org.pk), [str(self.medic1.pk)])
        self.assertEqual(found[str(self.medic1.pk)]["odometer"].at, day(3, 5))

    def test_another_vehicle_or_agency_finds_nothing(self):
        root = self.record(41000)["odometer"]
        self.refuses("READING_NOT_FOUND", self.replace, root, 41000, day(3, 1), vehicle=self.medic2)
        stranger = type(self.medic1)(pk=str(uuid4()))
        self.refuses("VEHICLE_NOT_FOUND", self.record, 1, vehicle=stranger)


class DatabaseTests(ReadingCase):
    """What the commands never do, the database refuses as well."""

    def setUp(self):
        super().setUp()
        self.at(day(3, 5))
        self.root = OdometerEntry.objects.get(pk=self.record(41000, day(3, 1))["odometer"])

    def insert(self, command_type, **values):
        receipt = self.receipt(command_type)
        pk = str(uuid4())
        return OdometerEntry.objects.create(
            **{
                "id": pk,
                "root_entry_id": pk,
                "organization": self.org,
                "command": receipt,
                "operation_id": receipt.operation_id,
                "recorded_at": receipt.recorded_at,
                "actor_user": self.officer,
                "actor_roles_at_time": ["VEHICLE_OFFICER"],
                "vehicle": self.medic1,
                "value": Decimal(41000),
                "unit": MI,
                "performed_at": day(3, 2),
                "prior_entry": self.root,
                **values,
            }
        )

    def refused_by_database(self, message, command_type, **values):
        with self.assertRaisesMessage(DatabaseError, message), transaction.atomic():
            self.insert(command_type, **values)

    def test_the_command_and_the_kind_of_reading_must_agree(self):
        record, replace = readings.READING_RECORD, readings.READING_REPLACE
        receipt = "reading receipt attribution mismatch"
        self.refused_by_database(receipt, "ODOMETER_RECORD")
        self.refused_by_database(receipt, record, performed_at=None)
        self.refused_by_database(receipt, readings.READING_CORRECT)
        self.refused_by_database(
            "a reading cannot be taken in the future", record, performed_at=day(3, 6)
        )
        self.refused_by_database("a replacement names the reading it replaces", replace)
        self.insert(record)

    def test_a_replacement_must_fit_the_reading_it_replaces(self):
        replace, mismatch = readings.READING_REPLACE, "reading replacement scope mismatch"
        good = {"replaces_entry": self.root, "prior_entry": None}
        self.refused_by_database(mismatch, readings.READING_RECORD, **good)
        self.refused_by_database(mismatch, replace, **{**good, "vehicle": self.medic2})
        self.refused_by_database(mismatch, replace, **{**good, "unit": "km"})
        # The chain it replaces is no neighbor.
        self.refused_by_database(
            "previous reading is not the latest valid reading",
            replace,
            **{**good, "prior_entry": self.root},
        )
        new = self.insert(replace, **good)
        self.refused_by_database(mismatch, replace, **{**good, "prior_entry": new})
        self.grant(self.officer, "CREW")
        live = self.reading(self.medic2, 5, actor=self.officer).body["entry_id"]
        self.refused_by_database(
            mismatch,
            replace,
            replaces_entry_id=live,
            vehicle=self.medic2,
            prior_entry=None,
        )
