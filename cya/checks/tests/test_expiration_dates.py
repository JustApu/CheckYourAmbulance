"""Checks that record an expiration date, and the date in use (SPEC 7.10 EXD, issue #880)."""

from datetime import date, timedelta

from django.db import DatabaseError, connection, transaction

from cya.checks.commands import CheckError, correct_check, invalidate_chain, record_check
from cya.checks.models import CheckRecord
from cya.core.models import AuditEvent
from cya.deficiencies.tests.support import DeficiencyCase
from cya.inspections.workflows import _observed
from cya.kits.tests.support import KitCase
from cya.seals.dates_in_use import DateKey, dates_in_use

DAY = date(2026, 6, 1)  # KitCase's clock starts on this day (UTC station zone)
SOON, LATER, OVER = DAY + timedelta(days=9), DAY + timedelta(days=300), DAY - timedelta(days=1)


class DatedCase(DeficiencyCase, KitCase):
    def setUp(self):
        super().setUp()
        self.version_id = self.published_version(
            [
                self.spec(self.suction, 10, expiration_tracked=True),
                self.spec(
                    self.masks,
                    20,
                    kind="QUANTITY",
                    expected_quantity=6,
                    expiration_tracked=True,
                ),
                self.spec(self.siren, 30),
            ]
        )
        self.clock.set(self.at(hours=5))

    def record(self, item=None, vehicle=None, actor=None, **fields):
        fields = {
            key: value.isoformat() if isinstance(value, date) else value
            for key, value in fields.items()
        }
        body = record_check(
            vehicle_id=str((vehicle or self.vehicle).pk),
            item_id=str((item or self.suction).pk),
            checklist_version_id=self.version_id,
            **{"outcome": "PASSED", "purpose": "ROUTINE", **fields},
            **self.context(actor or self.crew),
        ).body
        return CheckRecord.objects.get(pk=body["check_id"])

    def refused(self, code, call=None, **fields):
        before = CheckRecord.objects.count()
        with self.assertRaises(CheckError) as caught:
            (call or self.record)(**fields)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertEqual(CheckRecord.objects.count(), before)

    def correct(self, root, tip=None, outcome="PASSED", **fields):
        body = correct_check(
            check_id=str(root.pk),
            expected_tip_check_id=str((tip or root).pk),
            outcome=outcome,
            **fields,
            **self.context(self.crew),
        ).body
        return CheckRecord.objects.get(pk=body["check_id"])

    def in_use(self, item=None, at=None, vehicle=None):
        """The date in use of a loose item, or None."""
        key = DateKey(str((vehicle or self.vehicle).pk), str((item or self.suction).pk))
        found = dates_in_use(str(self.org.pk), [key], at=at or self.clock.now).get(key)
        return found and found.expires_on


class HistoryTests(DatedCase):
    def test_history_shows_the_date_or_why_there_is_none(self):  # EXD-1, EXD-3
        row = self.record(expiration_date=SOON)
        self.assertEqual(_observed(row, row.item_def)["expires_on"], SOON)
        row.observed_date, row.date_reading = None, "UNREADABLE"
        shown = _observed(row, row.item_def)
        self.assertEqual(shown["no_date"], "Expiration date missing or not readable")
        self.assertTrue(shown["tracked"])
        self.assertIsNone(_observed(row, None)["kind"], "a kit presence check has no definition")


class RecordedDateTests(DatedCase):
    def test_the_date_is_stored_with_the_check_and_audited(self):
        row = self.record(expiration_date=SOON)
        self.assertEqual((row.observed_date, row.date_reading), (SOON, "DATED"))
        values = AuditEvent.objects.get(action="CHECK_RECORD").new_snapshot["values"]
        self.assertEqual(
            (values["expiration_date"], values["date_reading"]), (SOON.isoformat(), "DATED")
        )

    def test_a_check_without_its_date_is_refused(self):
        self.refused("EXPIRATION_DATE_REQUIRED")
        self.refused("INVALID_OUTCOME", expiration_date=OVER)
        self.refused("INVALID_OBSERVATION", expiration_date="2026-06")
        self.refused("INVALID_OBSERVATION", item=self.siren, expiration_date=SOON)

    def test_an_item_can_be_used_on_its_date_in_the_agencys_day(self):
        self.assertEqual(self.record(expiration_date=DAY).outcome, "PASSED")
        self.clock.set(self.at(hours=1, days=1))
        self.refused("INVALID_OUTCOME", expiration_date=DAY)

    def test_the_same_operation_with_another_date_applies_nothing(self):
        context = self.context(self.crew)
        request = {
            "vehicle_id": str(self.vehicle.pk),
            "item_id": str(self.suction.pk),
            "checklist_version_id": self.version_id,
            "outcome": "PASSED",
            "purpose": "ROUTINE",
        }
        first = record_check(**request, expiration_date=SOON.isoformat(), **context)
        again = record_check(**request, expiration_date=SOON.isoformat(), **context)
        self.assertEqual(first.body["check_id"], again.body["check_id"])
        other = record_check(**request, expiration_date=LATER.isoformat(), **context)
        self.assertTrue(other.operation_reused)
        self.assertEqual(CheckRecord.objects.get().observed_date, SOON)

    def test_the_database_refuses_a_reading_that_does_not_fit(self):
        row = self.record(expiration_date=SOON)
        names = [f.column for f in CheckRecord._meta.concrete_fields]
        for change in (
            {"date_reading": "NULL"},
            {"observed_date": "NULL"},
            {"date_reading": "'UNREADABLE'"},
            {"date_reading": "'OTHER'"},
        ):
            picked = ", ".join(change.get(name, f"`{name}`") for name in names)
            columns = ", ".join(f"`{name}`" for name in names)
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(DatabaseError, "check_date_or_reason"),
                transaction.atomic(),
                connection.cursor() as cursor,
            ):
                cursor.execute(
                    f"INSERT INTO check_record ({columns}) SELECT {picked}"
                    " FROM check_record WHERE id=%s",
                    [row.pk],
                )


class CorrectedDateTests(DatedCase):
    def test_a_correction_changes_the_date_or_keeps_it(self):
        root = self.record(expiration_date=SOON)
        kept = self.correct(root)
        self.assertEqual((kept.observed_date, kept.date_reading), (SOON, "DATED"))
        changed = self.correct(root, kept, expiration_date=LATER.isoformat())
        self.assertEqual(changed.observed_date, LATER)
        self.assertEqual(self.in_use(), LATER)

    def test_a_correction_is_judged_by_the_day_of_the_original(self):
        root = self.record(expiration_date=SOON)
        self.clock.set(self.at(days=30))
        self.assertEqual(self.correct(root, expiration_date=DAY.isoformat()).outcome, "PASSED")
        self.assertEqual(self.in_use(), DAY)

    def test_a_correction_cannot_pass_an_expired_date(self):
        root = self.record(expiration_date=SOON)
        with self.assertRaises(CheckError) as caught:
            self.correct(root, expiration_date=OVER.isoformat())
        self.assertEqual(caught.exception.code, "INVALID_OUTCOME")


class DateInUseTests(DatedCase):
    def test_the_latest_check_with_a_date_counts(self):
        self.assertIsNone(self.in_use())
        self.record(expiration_date=SOON)
        before = self.clock.now
        self.record(expiration_date=LATER)
        self.assertEqual(self.in_use(), LATER)
        self.assertEqual(self.in_use(at=before), SOON)
        self.assertIsNone(self.in_use(vehicle=self.vehicle_b))

    def test_who_read_it_and_when(self):
        row = self.record(expiration_date=SOON)
        key = DateKey(str(self.vehicle.pk), str(self.suction.pk))
        found = dates_in_use(str(self.org.pk), [key], at=self.clock.now)[key]
        self.assertEqual(
            (found.read_at, found.reader_ids, found.source, found.source_id),
            (row.recorded_at, (str(self.crew.pk),), "CHECK", str(row.pk)),
        )

    def test_unable_to_inspect_keeps_the_date_and_nothing_there_ends_it(self):
        self.record(item=self.masks, quantity=6, expiration_date=SOON)
        self.failed(self.masks, outcome="UNABLE_TO_INSPECT", explanation="Synthetic.")
        self.assertEqual(self.in_use(self.masks), SOON)
        self.failed(self.masks, quantity=0)
        self.assertIsNone(self.in_use(self.masks))
        self.record(item=self.masks, quantity=6, expiration_date=LATER)
        self.assertEqual(self.in_use(self.masks), LATER)

    def test_an_unreadable_date_keeps_the_earlier_one(self):
        self.record(expiration_date=SOON)
        self.failed(no_date_reason="UNREADABLE")
        self.assertEqual(self.in_use(), SOON)

    def test_an_invalidated_check_gives_no_date(self):
        self.record(expiration_date=SOON)
        mistaken = self.record(expiration_date=LATER)
        invalidate_chain(
            check_id=str(mistaken.pk), explanation="Synthetic.", **self.context(self.admin)
        )
        self.assertEqual(self.in_use(), SOON)

    def test_a_correction_keeps_the_place_in_time_of_its_original(self):
        first = self.record(expiration_date=SOON)
        self.record(expiration_date=LATER)
        self.correct(first, expiration_date=(SOON + timedelta(days=1)).isoformat())
        self.assertEqual(self.in_use(), LATER)

    def test_many_items_are_read_with_the_same_queries(self):
        from django.test.utils import CaptureQueriesContext

        self.record(expiration_date=SOON)
        self.record(item=self.masks, quantity=6, expiration_date=LATER)
        one = [DateKey(str(self.vehicle.pk), str(self.suction.pk))]
        many = [
            DateKey(str(v.pk), str(i.pk)) for v in self.vehicles for i in (self.suction, self.masks)
        ]
        counts = []
        for keys in (one, many):
            with CaptureQueriesContext(connection) as captured:
                dates_in_use(str(self.org.pk), keys, at=self.clock.now)
            counts.append(len(captured))
        self.assertEqual(*counts)


class KitDateTests(DatedCase):
    def test_a_kits_dates_move_with_the_kit(self):
        kits = [self.add_kit(f"Synthetic kit {n}").body["kit_id"] for n in (1, 2)]
        slot = kits[0]
        self.version_id = self.published_version(
            [self.spec(self.kit_item, kit_id=slot, expiration_tracked=True)]
        )
        self.record(item=self.kit_item, kit_id=kits[0], expiration_date=SOON)
        self.move(kits[0], self.vehicle_b)
        keys = [
            DateKey(str(self.vehicle_b.pk), str(self.kit_item.pk), kits[0]),
            DateKey(str(self.vehicle.pk), str(self.kit_item.pk), kits[1]),
        ]
        found = dates_in_use(str(self.org.pk), keys, at=self.clock.now)
        self.assertEqual({key: value.expires_on for key, value in found.items()}, {keys[0]: SOON})
