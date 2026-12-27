"""Work records and the rules they complete (SPEC 19.0.0 MWK-1 to MWK-5, AC-59(1) to (5), AC-60)."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

from django.db import DatabaseError, transaction

from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.maintenance import readings, rules, work
from cya.maintenance.due_list import due_items
from cya.maintenance.models import (
    MaintenanceCompletion,
    MaintenanceWork,
    MaintenanceWorkDraft,
    MaintenanceWorkVersion,
)
from cya.maintenance.rules import Start
from cya.maintenance.tests.test_readings import MI, ReadingCase, day
from cya.maintenance.tests.test_rules import OIL, YEARLY
from cya.maintenance.vehicles import ReadingRefused
from cya.maintenance.work import WorkRefused, WorkText
from cya.odometer.models import OdometerEntry


class WorkCase(ReadingCase):
    def setUp(self):
        super().setUp()
        self.at(day(1, 10))
        self.oil = self.rule(OIL, Start(date(2026, 1, 1), odometer=Decimal(35000)))

    def text(self, performed_at=None, odometer=None, **values):
        if odometer is not None:
            values["readings"] = {"odometer": (Decimal(odometer), MI)}
        return WorkText(
            **{
                "kind": "PREVENTIVE",
                "performed_at": performed_at or day(1, 10),
                "description": "Oil and filter changed",
                "performed_by": "Station 1 garage",
                "rule_ids": (self.oil,),
                **values,
            }
        )

    def post(self, text=None, *, actor=None, vehicle=None, **values):
        return self.do(
            work.post_work,
            actor=actor,
            vehicle_id=str((vehicle or self.medic1).pk),
            text=text or self.text(odometer=40000),
            **values,
        )

    def correct(self, work_id, text, *, revision=1, reason="Wrong day", actor=None, **values):
        return self.do(
            work.correct_work,
            actor=actor,
            work_id=work_id,
            expected_revision=revision,
            text=text,
            reason=reason,
            **values,
        )

    def void(self, work_id, *, revision=1, reason="Not done"):
        return self.do(work.void_work, work_id=work_id, expected_revision=revision, reason=reason)

    def not_done(self, code, call, *args, field=None, error=WorkRefused, **values):
        """Refused, and nothing at all was written."""

        def rows():
            return tuple(
                model.objects.count()
                for model in (
                    CommandReceipt,
                    OdometerEntry,
                    MaintenanceWorkVersion,
                    MaintenanceCompletion,
                )
            )

        before = rows()
        with self.assertRaises(error) as caught:
            call(*args, **values)
        self.assertEqual(caught.exception.reason_code, code)
        if field is not None:
            self.assertEqual(caught.exception.field, field)
        self.assertEqual(rows(), before)

    def due(self, at, rule_id=None):
        (item,) = (
            item
            for item in due_items(self.org, at=at)
            if str(item.version.rule_id) == (rule_id or self.oil)
        )
        return item


class DueTests(WorkCase):
    def test_a_rule_counts_from_the_work_that_completed_it(self):
        """AC-59(1): whichever of the date and the miles comes first."""
        self.post()
        self.at(day(3, 1))
        self.record(44500, confirm=("odometer",))
        self.assertEqual(self.due(day(3, 1)).state, "due_soon")
        self.at(day(3, 1, 13))
        self.record(45000)
        self.assertEqual(self.due(day(3, 1)).state, "overdue")

    def test_late_work_moves_the_next_date_unless_the_calendar_is_fixed(self):
        """AC-59(2)."""
        start = Start(date(2025, 1, 5))
        moving = self.rule(YEARLY, start)
        fixed = self.rule(replace(YEARLY, name="Inspection", fixed_calendar=True), start)
        self.at(day(2, 20))
        self.post(self.text(day(2, 20), rule_ids=(moving, fixed)))
        self.assertEqual(self.due(day(2, 21), moving).due_on, date(2027, 2, 20))
        self.assertEqual(self.due(day(2, 21), fixed).due_on, date(2027, 1, 5))

    def test_correcting_or_voiding_gives_the_state_it_would_have_had(self):
        """AC-59(5)."""
        entries = self.post()
        self.assertEqual(self.due(day(1, 11)).due_on, date(2026, 7, 10))
        self.at(day(1, 12))
        work_id = entries["work_id"]
        self.correct(work_id, self.text(day(1, 5)))
        self.assertEqual(self.due(day(1, 12)).due_on, date(2026, 7, 5))
        self.do(
            readings.correct_reading,
            vehicle_id=str(self.medic1.pk),
            kind="odometer",
            reading_id=entries["entries"]["odometer"],
            expected_tip_id=entries["entries"]["odometer"],
            value=Decimal(39000),
            reason="Misread",
        )
        usage = next(p for p in self.due(day(1, 12)).result.parts if p.kind == "usage")
        self.assertEqual(usage.due_value, 44000)
        self.void(work_id, revision=2)
        self.assertEqual(self.due(day(1, 12)).due_on, date(2026, 7, 1))

    def test_an_invalidated_reading_makes_the_usage_part_unknown(self):
        entries = self.post()["entries"]
        self.do(
            readings.invalidate_reading,
            actor=self.admin,
            vehicle_id=str(self.medic1.pk),
            kind="odometer",
            reading_id=entries["odometer"],
            reason="Other vehicle",
        )
        usage = next(p for p in self.due(day(1, 11)).result.parts if p.kind == "usage")
        self.assertEqual(usage.state, "unknown")

    def test_work_that_names_no_rule_completes_none(self):
        self.post(self.text(kind="REPAIR", rule_ids=()))
        self.assertEqual(self.due(day(1, 11)).due_on, date(2026, 7, 1))


class DraftTests(WorkCase):
    def save(self, text=None, **values):
        return self.do(
            work.save_draft,
            vehicle_id=str(self.medic1.pk),
            text=text or WorkText(kind="OTHER"),
            **values,
        )

    def test_a_draft_changes_nothing_until_it_is_posted(self):
        """AC-60(1)."""
        before = self.due(day(1, 11)).due_on
        draft = self.save()
        text = self.text(odometer=40000)
        again = self.save(text, draft_id=draft["draft_id"], expected_revision=1)
        self.assertEqual(again["revision"], 2)
        self.assertEqual(self.due(day(1, 11)).due_on, before)
        self.assertFalse(OdometerEntry.objects.exists() or MaintenanceWork.objects.exists())
        stored = work.current_draft(str(self.org.pk), draft["draft_id"])
        self.assertEqual(work.clean_work(work.draft_text(stored)), work.clean_work(text))
        body = self.post(text, draft_id=draft["draft_id"], expected_revision=2)
        stored.refresh_from_db()
        self.assertEqual((stored.state, str(stored.work_id)), ("POSTED", body["work_id"]))
        for call in (self.post, self.save):
            self.not_done(
                "DRAFT_CLOSED", call, text, draft_id=draft["draft_id"], expected_revision=3
            )

    def test_a_cancelled_draft_stays_and_is_closed(self):
        draft = self.save()
        cancel = {"draft_id": draft["draft_id"], "expected_revision": 1}
        self.not_done(
            "STALE_DRAFT", self.do, work.cancel_draft, **{**cancel, "expected_revision": 2}
        )
        self.do(work.cancel_draft, **cancel)
        self.assertEqual(MaintenanceWorkDraft.objects.get().state, "CANCELLED")
        self.not_done(
            "DRAFT_CLOSED", self.do, work.cancel_draft, **{**cancel, "expected_revision": 2}
        )
        with self.assertRaises(DatabaseError), transaction.atomic():
            MaintenanceWorkDraft.objects.all().delete()
        with self.assertRaises(DatabaseError), transaction.atomic():
            MaintenanceWorkDraft.objects.update(state="OPEN")

    def test_a_draft_belongs_to_its_vehicle(self):
        draft = self.save()
        self.not_done(
            "DRAFT_NOT_FOUND",
            self.post,
            self.text(rule_ids=()),
            vehicle=self.medic2,
            draft_id=draft["draft_id"],
            expected_revision=1,
        )


class PostTests(WorkCase):
    def test_posting_is_all_or_nothing_and_a_repeat_posts_nothing_new(self):
        """AC-60(1)."""
        self.record(39000, day(1, 9))
        self.not_done(
            "ANOMALY_CONFIRMATION_REQUIRED",
            self.post,
            self.text(odometer=38000),
            error=ReadingRefused,
            field="odometer",
        )
        context = self.context(self.officer)
        values = {"vehicle_id": str(self.medic1.pk), "text": self.text(odometer=39500)}
        one = work.post_work(**values, **context)
        context["request_attempt_id"] = str(uuid4())
        two = work.post_work(**values, **context)
        self.assertEqual((one.body, two.replayed), (two.body, True))
        self.assertEqual(MaintenanceWork.objects.count(), 1)
        version = MaintenanceWorkVersion.objects.get()
        entry = OdometerEntry.objects.get(pk=one.body["entries"]["odometer"])
        self.assertEqual(
            (entry.performed_at, str(entry.command_id)),
            (version.performed_at, str(version.command_id)),
        )

    def test_what_posting_needs(self):
        good = self.text()
        ended = self.rule(YEARLY)
        self.do(rules.end_rule, rule_id=ended, expected_revision=1, reason="Sold")
        other = self.rule(YEARLY, vehicle=self.medic2)
        for code, field, change in (
            ("INVALID_WORK", "kind", {"kind": "CLEANING"}),
            ("INVALID_WORK", "kind", {"kind": []}),
            ("INVALID_WORK", "description", {"description": "  "}),
            ("INVALID_WORK", "description", {"description": 5}),
            ("INVALID_WORK", "performed_by", {"performed_by": ""}),
            ("INVALID_WORK", "performed_by", {"performed_by": "x" * 201}),
            ("INVALID_WORK", "performed_at", {"performed_at": None}),
            ("DONE_IN_FUTURE", "performed_at", {"performed_at": day(1, 11)}),
            ("INVALID_WORK", "rules", {"rule_ids": ("oil",)}),
            ("INVALID_WORK", "rules", {"rule_ids": self.oil}),
            ("RULE_NOT_FOUND", "rules", {"rule_ids": (str(uuid4()),)}),
            ("RULE_NOT_FOUND", "rules", {"rule_ids": (other,)}),
            ("RULE_ENDED", "rules", {"rule_ids": (ended,)}),
        ):
            with self.subTest(code=code, change=str(change)):
                self.not_done(code, self.post, replace(good, **change), field=field)
        self.not_done(
            "INVALID_TIME",
            self.post,
            replace(good, performed_at=datetime(2026, 1, 1)),  # noqa: DTZ001
            error=ReadingRefused,
        )
        for change in ({"readings": []}, {"readings": {"speed": 1}}):
            self.not_done(
                "INVALID_READING", self.post, replace(good, **change), error=ReadingRefused
            )
        self.not_done("INVALID_WORK", self.post, "text")
        self.not_done("INVALID_WORK", self.post, good, expected_revision=1)
        self.not_done(
            "INVALID_WORK", self.post, good, draft_id=str(uuid4()), expected_revision=True
        )

    def test_old_work_is_posted_with_both_times(self):
        self.at(day(3, 5))
        self.post(self.text(datetime(2019, 6, 1, 8, tzinfo=UTC)))
        version = MaintenanceWorkVersion.objects.get()
        self.assertEqual((version.performed_at.year, version.recorded_at), (2019, day(3, 5)))

    def test_every_command_needs_record_work(self):
        body, draft = self.post(), {"vehicle_id": str(self.medic1.pk), "text": self.text()}
        denied = AuditEvent.objects.filter(outcome="DENIED").count()
        target = {"work_id": body["work_id"], "expected_revision": 1, "reason": "No"}
        calls = (
            (work.save_draft, draft),
            (work.post_work, draft),
            (work.correct_work, {**target, "text": self.text()}),
            (work.void_work, target),
            (work.cancel_draft, {"draft_id": str(uuid4()), "expected_revision": 1}),
        )
        for command, values in calls:
            with self.subTest(command=command.__name__), self.assertRaises(CommandDenied):
                self.do(command, actor=self.crew, **values)
        after = AuditEvent.objects.filter(outcome="DENIED").count()
        self.assertEqual(after - denied, len(calls))


class CorrectionTests(WorkCase):
    def test_every_version_and_its_reason_is_kept(self):
        """AC-60(2)."""
        work_id = self.post()["work_id"]
        self.at(day(1, 12))
        self.correct(work_id, self.text(day(1, 9), description="Oil, filter and plug"))
        self.void(work_id, revision=2)
        rows = MaintenanceWorkVersion.objects.order_by("revision")
        self.assertEqual(
            [(row.event, row.reason, row.performed_at) for row in rows],
            [
                ("POSTED", None, day(1, 10)),
                ("CORRECTED", "Wrong day", day(1, 9)),
                ("VOIDED", "Not done", day(1, 9)),
            ],
        )
        self.not_done("WORK_VOIDED", self.void, work_id, revision=3)
        self.not_done("WORK_VOIDED", self.correct, work_id, self.text(), revision=3)
        # Its reading remains in effect (MWK-4).
        self.assertEqual(self.latest(), 40000)

    def test_a_correction_leaves_the_reading_unless_its_author_replaces_it(self):
        """MTR-3."""
        body = self.post()
        work_id, first = body["work_id"], body["entries"]["odometer"]
        self.at(day(1, 12))
        self.correct(work_id, self.text(day(1, 9)))
        self.assertEqual(OdometerEntry.objects.get().performed_at, day(1, 10))
        moved = self.text(day(1, 8), odometer=40000)
        self.not_done(
            "READING_NOT_YOURS",
            self.correct,
            work_id,
            moved,
            revision=2,
            replace=("odometer",),
            actor=self.admin,
            error=ReadingRefused,
        )
        self.not_done(
            "WORK_HAS_READING", self.correct, work_id, moved, revision=2, error=ReadingRefused
        )
        second = self.correct(work_id, moved, revision=2, replace=("odometer",))["entries"]
        entry = OdometerEntry.objects.get(pk=second["odometer"])
        self.assertEqual((str(entry.replaces_entry_id), entry.performed_at), (first, day(1, 8)))
        version = work.current_work(str(self.org.pk), work_id)
        self.assertEqual(str(version.odometer_reading_id), str(entry.pk))

    def test_a_reading_replaced_on_its_own_stays_the_works(self):
        body = self.post()
        self.at(day(1, 12))
        new = self.replace(body["entries"]["odometer"], 40100, day(1, 9))["odometer"]
        version = work.current_work(str(self.org.pk), body["work_id"])
        found = work.readings_of(str(self.org.pk), version)["odometer"]
        self.assertEqual((found.root_id, found.value), (new, 40100))

    def test_a_missing_reading_is_added_by_a_correction(self):
        """MWK-5, MDUE-4."""
        work_id = self.post(self.text())["work_id"]
        usage = next(p for p in self.due(day(1, 11)).result.parts if p.kind == "usage")
        self.assertEqual(usage.state, "unknown")
        self.correct(work_id, self.text(odometer=40000), reason="Reading added")
        usage = next(p for p in self.due(day(1, 11)).result.parts if p.kind == "usage")
        self.assertEqual((usage.state, usage.due_value), ("not_due", 45000))

    def test_refusals(self):
        work_id = self.post()["work_id"]
        self.not_done("STALE_WORK", self.correct, work_id, self.text(), revision=2)
        self.not_done("INVALID_WORK", self.correct, work_id, self.text(), revision=True)
        self.not_done(
            "INVALID_WORK", self.correct, work_id, self.text(), reason=" ", field="reason"
        )
        self.not_done("INVALID_WORK", self.void, work_id, reason=None, field="reason")
        self.not_done("WORK_NOT_FOUND", self.void, str(uuid4()))
        # A rule that ended since then stays named; it cannot be newly named.
        self.do(rules.end_rule, rule_id=self.oil, expected_revision=1, reason="Sold")
        self.correct(work_id, self.text(description="Oil"))
        self.correct(work_id, self.text(rule_ids=()), revision=2)
        self.not_done("RULE_ENDED", self.correct, work_id, self.text(), revision=3)

    def test_the_database_keeps_history_and_vehicles_apart(self):
        self.post()
        version = MaintenanceWorkVersion.objects.get()
        for rows in (MaintenanceWork, MaintenanceWorkVersion, MaintenanceCompletion):
            for change in (
                rows.objects.all().delete,
                lambda rows=rows: rows.objects.update(id="x"),
            ):
                with self.assertRaises(DatabaseError), transaction.atomic():
                    change()
        other_rule = self.rule(YEARLY, vehicle=self.medic2)
        with (
            self.assertRaisesMessage(DatabaseError, "work completes rules of its own vehicle"),
            transaction.atomic(),
        ):
            MaintenanceCompletion.objects.create(
                organization=self.org, version=version, rule_id=other_rule
            )
        other = self.record(100, vehicle=self.medic2)["odometer"]
        fields = {f.attname: getattr(version, f.attname) for f in version._meta.concrete_fields}
        for change, message in (
            ({}, "maintenance receipt attribution mismatch"),
            ({"revision": 3}, "maintenance revision mismatch"),
            (
                {"odometer_reading_id": other, "command": self.receipt(work.WORK_CORRECT)},
                "work names a reading of its own vehicle",
            ),
        ):
            receipt = change.pop("command", None)
            values = {
                **fields,
                "id": str(uuid4()),
                "revision": 2,
                "event": "CORRECTED",
                "reason": "x",
                **change,
            }
            if receipt is not None:
                values.update(command_id=receipt.pk, recorded_at=receipt.recorded_at)
            with (
                self.subTest(message=message),
                self.assertRaisesMessage(DatabaseError, message),
                transaction.atomic(),
            ):
                MaintenanceWorkVersion.objects.create(**values)
