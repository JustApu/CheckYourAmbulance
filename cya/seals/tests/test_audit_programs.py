"""Audit programs and exemptions: commands and database rules (SPEC 18.0.0 KAUD-1, KAUD-4;
issue #608)."""

from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, OperationalError, transaction

from cya.accounts.fields import new_id
from cya.core.audit_commands import CommandDenied
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.kits.definitions import set_kit_definition_active
from cya.seals.audit_programs import (
    AuditProgramError,
    end_audit_program,
    exempt_from_audits,
    set_audit_program,
)
from cya.seals.models import KitAuditExemption, KitAuditProgram, SealEvent
from cya.seals.tests.audit_support import AuditCase

DB_REFUSALS = (DatabaseError, IntegrityError, OperationalError)


class AuditProgramCommandTests(AuditCase):
    def random_program(self, **overrides):
        fields = {
            "subject": "KIT_DEFINITION",
            "kit_definition_id": self.definition,
            "mode": "RANDOM",
            "period_days": 30,
            "select_count": 2,
        }
        fields.update(overrides)
        return set_audit_program(**fields, **self.program_context())

    def test_crew_supply_and_vehicle_officers_are_refused(self):
        for actor in (self.crew, self.officer):
            with self.subTest(actor=actor.pk), self.assertRaises(CommandDenied):
                set_audit_program(
                    subject="CABINETS", mode="PERIODIC", period_days=30, **self.context(actor)
                )
        self.assertFalse(KitAuditProgram.objects.exists())

    def test_a_supervisor_sets_up_changes_and_ends_a_program_as_revisions(self):
        created = self.random_program()
        program_id = created.body["program_id"]
        self.assertEqual(created.body["revision"], 1)
        changed = self.random_program(program_id=program_id, select_count=None, select_percent=25)
        self.assertEqual(changed.body["revision"], 2)
        with self.assertRaises(AuditProgramError) as same:
            self.random_program(program_id=program_id, select_count=None, select_percent=25)
        self.assertEqual(same.exception.code, "NO_CHANGE")
        ended = end_audit_program(program_id=program_id, **self.program_context(self.admin))
        self.assertEqual(ended.body["revision"], 3)
        rows = list(KitAuditProgram.objects.filter(program_id=program_id).order_by("revision"))
        self.assertEqual([r.active for r in rows], [True, True, False])
        self.assertEqual([r.select_percent for r in rows], [None, 25, 25])
        with self.assertRaises(AuditProgramError):
            self.random_program(program_id=program_id, select_count=3)
        with self.assertRaises(AuditProgramError):
            end_audit_program(program_id=program_id, **self.program_context())

    def test_a_program_keeps_its_subject(self):
        program_id = self.random_program().body["program_id"]
        with self.assertRaises(AuditProgramError):
            set_audit_program(
                program_id=program_id,
                subject="CABINETS",
                mode="RANDOM",
                period_days=30,
                select_count=2,
                **self.program_context(),
            )

    def test_a_program_keeps_its_mode_and_period(self):
        # Review of #608: the period index is counted in the program's period, so a change of
        # period_days (or of mode, which sets the period length) is a new program.
        program_id = self.random_program().body["program_id"]
        for change in ({"period_days": 14}, {"mode": "PERIODIC", "select_count": None}):
            with self.subTest(change), self.assertRaises(AuditProgramError) as refused:
                self.random_program(program_id=program_id, **change)
            self.assertEqual(refused.exception.code, "KIT_AUDIT_PERIOD_FIXED")
            self.assertIn("start a new program for a different period", str(refused.exception))
        self.assertEqual(KitAuditProgram.objects.count(), 1)

    def test_settings_are_validated(self):
        bad = [
            {"mode": "PERIODIC", "select_count": 2},
            {"mode": "RANDOM", "select_count": None},
            {"mode": "RANDOM", "select_count": 2, "select_percent": 10},
            {"select_percent": 101, "select_count": None},
            {"period_days": 0},
            {"period_days": 366},
            {"min_days": 0},
            {"mode": "WEEKLY"},
            {"kit_definition_id": None},
            {"kit_definition_id": str(uuid4())},
        ]
        for overrides in bad:
            with self.subTest(overrides), self.assertRaises((AuditProgramError, ValueError)):
                self.random_program(**overrides)
        with self.assertRaises(AuditProgramError):
            set_audit_program(
                subject="CABINETS",
                kit_definition_id=self.definition,
                mode="PERIODIC",
                period_days=7,
                **self.program_context(),
            )
        self.assertFalse(KitAuditProgram.objects.exists())

    def test_an_inactive_kit_definition_is_refused(self):
        set_kit_definition_active(definition_id=self.definition, active=False, **self.context())
        with self.assertRaises(AuditProgramError):
            self.random_program()

    def test_exemption_needs_a_sealable_subject_reason_and_at_most_365_days(self):
        kit_id = self.defined_kit("Exempt me")
        plain = self.defined_kit("Not sealable", sealable=False)
        context = self.program_context()
        with self.assertRaises(AuditProgramError):
            exempt_from_audits(kit_id=plain, reason="Away", days=5, **context)
        for reason, days in (("  ", 5), ("Away", 0), ("Away", 366), ("x" * 4001, 5)):
            with self.subTest(days=days), self.assertRaises(AuditProgramError):
                exempt_from_audits(kit_id=kit_id, reason=reason, days=days, **context)
        with self.assertRaises(AuditProgramError):
            exempt_from_audits(
                vehicle_id=str(self.vehicle.pk), slot_id=self.slot, reason="Away", days=5, **context
            )
        with self.assertRaises(CommandDenied):
            exempt_from_audits(kit_id=kit_id, reason="Away", days=5, **self.context(self.crew))
        done = exempt_from_audits(
            kit_id=kit_id, reason="Out for repair at the vendor", days=14, **context
        )
        row = KitAuditExemption.objects.get(pk=done.body["exemption_id"])
        self.assertEqual(row.ends_at - row.recorded_at, timedelta(days=14))
        self.assertEqual(row.actor_user_id, self.supervisor.pk)
        snapshot = AuditEvent.objects.get(command_id=row.command_id).new_snapshot
        self.assertNotIn("vendor", str(snapshot))
        self.assertNotIn("vendor", str(done.body))

    def test_a_cabinet_can_be_exempted(self):
        self.sealable_cabinet()
        done = exempt_from_audits(
            vehicle_id=str(self.vehicle.pk),
            slot_id=self.slot,
            reason="Cabinet door being repaired",
            days=3,
            **self.program_context(self.admin),
        )
        row = KitAuditExemption.objects.get(pk=done.body["exemption_id"])
        self.assertEqual(str(row.compartment_slot_id), self.slot)
        self.assertIsNone(row.kit_id)


class AuditProgramDatabaseRuleTests(AuditCase):
    def receipt(self, command_type, actor=None, **extra):
        return append_receipt(
            organization=self.org,
            operation_id=str(uuid4()),
            actor_user=actor or self.supervisor,
            command_type=command_type,
            request_digest="0" * 64,
            response_status=200,
            response_body={"code": "SYNTHETIC"},
            correlation_id=str(uuid4()),
            **extra,
        )

    def program_row(self, receipt, program_id, revision, **fields):
        values = {
            "subject": "CABINETS",
            "mode": "PERIODIC",
            "period_days": 7,
            "active": True,
        }
        values.update(fields)
        return KitAuditProgram.objects.create(
            organization=self.org,
            program_id=program_id,
            revision=revision,
            command=receipt,
            recorded_at=receipt.recorded_at,
            actor_user=self.supervisor,
            actor_roles_at_time=["SUPERVISOR"],
            **values,
        )

    def test_program_revisions_are_consecutive_and_append_only(self):
        program_id = set_audit_program(
            subject="CABINETS", mode="PERIODIC", period_days=7, **self.program_context()
        ).body["program_id"]
        for revision in (1, 3):
            with self.subTest(revision=revision), self.assertRaises(DB_REFUSALS):
                with transaction.atomic():
                    self.program_row(self.receipt("KIT_AUDIT_PROGRAM_SET"), program_id, revision)
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            self.program_row(
                self.receipt("KIT_AUDIT_PROGRAM_SET"),
                program_id,
                2,
                subject="KIT_DEFINITION",
                kit_definition_id=self.definition,
            )
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            self.program_row(self.receipt("SEAL_BREAK"), program_id, 2)
        for change in ({"period_days": 8}, {"mode": "RANDOM", "select_count": 1}):
            with (
                self.subTest(change),
                self.assertRaisesMessage(
                    DatabaseError, "a kit audit program keeps its mode and period"
                ),
                transaction.atomic(),
            ):
                self.program_row(self.receipt("KIT_AUDIT_PROGRAM_SET"), program_id, 2, **change)
        with transaction.atomic():
            self.program_row(self.receipt("KIT_AUDIT_PROGRAM_SET"), program_id, 2, min_days=3)
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            KitAuditProgram.objects.filter(program_id=program_id).update(period_days=8)
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            KitAuditProgram.objects.filter(program_id=program_id).delete()
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            self.program_row(self.receipt("KIT_AUDIT_PROGRAM_SET"), new_id(), 1, active=False)

    def test_nothing_follows_an_ended_revision(self):
        program_id = set_audit_program(
            subject="CABINETS", mode="PERIODIC", period_days=7, **self.program_context()
        ).body["program_id"]
        end_audit_program(program_id=program_id, **self.program_context())
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            self.program_row(self.receipt("KIT_AUDIT_PROGRAM_SET"), program_id, 3)

    def test_an_exemption_ends_within_365_days_and_is_append_only(self):
        kit_id = self.defined_kit("Exempt")
        with transaction.atomic():
            receipt = self.receipt("KIT_AUDIT_EXEMPT")
            row = KitAuditExemption.objects.create(
                organization=self.org,
                kit_id=kit_id,
                reason="Synthetic",
                ends_at=receipt.recorded_at + timedelta(days=365),
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=self.supervisor,
                actor_roles_at_time=["SUPERVISOR"],
            )
        for ends in (timedelta(days=366), timedelta(0)):
            with self.subTest(ends=ends), self.assertRaises(DB_REFUSALS):
                with transaction.atomic():
                    receipt = self.receipt("KIT_AUDIT_EXEMPT")
                    KitAuditExemption.objects.create(
                        organization=self.org,
                        kit_id=kit_id,
                        reason="Synthetic",
                        ends_at=receipt.recorded_at + ends,
                        command=receipt,
                        recorded_at=receipt.recorded_at,
                        actor_user=self.supervisor,
                        actor_roles_at_time=["SUPERVISOR"],
                    )
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            KitAuditExemption.objects.filter(pk=row.pk).update(reason="Changed")

    def test_a_person_cannot_record_a_worker_audit_event(self):
        kit_id = self.defined_kit("Kit")
        seal = self.synthetic_reseal(kit_id=kit_id)
        for event_type in ("AUDIT_REQUEST", "AUDIT_WITHDRAWN"):
            with self.subTest(event_type), self.assertRaises(DB_REFUSALS):
                with transaction.atomic():
                    receipt = self.receipt("SEAL_AUDIT_REQUEST")
                    SealEvent.objects.create(
                        organization=self.org,
                        vehicle=self.vehicle,
                        kit_id=kit_id,
                        sequence=2,
                        prior_event=seal,
                        event_type=event_type,
                        audit_request=seal if event_type == "AUDIT_WITHDRAWN" else None,
                        reason="no longer sealable" if event_type == "AUDIT_WITHDRAWN" else None,
                        command=receipt,
                        recorded_at=receipt.recorded_at,
                        actor_user=None,
                        actor_roles_at_time=[],
                    )

    def test_a_manual_request_still_needs_its_person(self):
        kit_id = self.defined_kit("Kit")
        seal = self.synthetic_reseal(kit_id=kit_id)
        with self.assertRaises(DB_REFUSALS), transaction.atomic():
            receipt = self.receipt("SEAL_AUDIT_REQUEST")
            SealEvent.objects.create(
                organization=self.org,
                vehicle=self.vehicle,
                kit_id=kit_id,
                sequence=2,
                prior_event=seal,
                event_type="AUDIT_REQUEST",
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=None,
                actor_roles_at_time=[],
            )
