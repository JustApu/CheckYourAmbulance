"""The audit-selection job (SPEC 18.0.0 KAUD-2 to KAUD-9, AC-53; issue #608)."""

import random
from collections import Counter
from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction

from cya.core.audit_commands import CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import CommandReceipt
from cya.kits.commands import record_kit_assignment
from cya.kits.sealable import designate_compartment_sealable, designate_kit_sealable
from cya.notifications.models import NotificationOutbox
from cya.operations.commands import set_vehicle_status
from cya.operations.models import VehicleStatusEvent
from cya.seals import audit_selection
from cya.seals.audit_programs import end_audit_program, exempt_from_audits, set_audit_program
from cya.seals.audit_selection import choose, select_audits
from cya.seals.commands import (
    SealError,
    _event_state,
    break_seal,
    request_seal_audit,
    start_inspection,
    verify_seal,
)
from cya.seals.models import KitAuditSelection, SealEvent
from cya.seals.readers import subjects, subjects_by_vehicle
from cya.seals.reseal import reseal
from cya.seals.tests.audit_support import AuditCase
from tools.command_identity import worker_operation_id


class SelectionCase(AuditCase):
    def setUp(self):
        super().setUp()
        # Room to back-date kits and seals after the fixture's own records.
        self.clock.set(self.clock.now + timedelta(days=200))

    def program(self, **fields):
        values = {
            "subject": "KIT_DEFINITION",
            "kit_definition_id": self.definition,
            "mode": "RANDOM",
            "period_days": 30,
            "select_count": 1,
        }
        values.update(fields)
        return set_audit_program(**values, **self.program_context()).body["program_id"]

    def sealed_kit(self, label, vehicle=None, *, days_ago=0):
        """A sealable kit resealed `days_ago` days before now (the clock then returns)."""
        now = self.clock.now
        self.clock.set(now - timedelta(days=days_ago, hours=1))
        kit_id = self.defined_kit(label, vehicle)
        self.clock.set(now - timedelta(days=days_ago))
        self.synthetic_reseal(vehicle=vehicle, kit_id=kit_id)
        self.clock.set(now)
        return kit_id

    def run_job(self):
        return select_audits(str(self.org.pk))

    def requests(self):
        return list(
            SealEvent.objects.filter(event_type="AUDIT_REQUEST").order_by("recorded_at", "id")
        )


class WeightedChoiceTests(SelectionCase):
    def test_choice_is_reproducible_and_favours_the_longest_unchecked(self):
        candidates = [
            {"subject": "kit", "id": f"k{n}", "vehicle_id": "v", "weight_days": w}
            for n, w in enumerate((1, 1, 1, 100))
        ]
        seeds = [f"{random.Random(n).getrandbits(128):032x}" for n in range(300)]
        picks = Counter(
            choose("RANDOM", candidates, period_days=30, seed=seed, select_count=1)[0]["id"]
            for seed in seeds
        )
        self.assertGreater(picks["k3"], 250)
        again = choose("RANDOM", candidates, period_days=30, seed=seeds[0], select_count=2)
        self.assertEqual(
            again, choose("RANDOM", candidates, period_days=30, seed=seeds[0], select_count=2)
        )
        self.assertEqual(len(again), 2)
        self.assertEqual(
            len(choose("RANDOM", candidates, period_days=30, seed=seeds[0], select_percent=30)),
            2,  # 30% of 4, rounded up
        )
        self.assertEqual(
            [c["id"] for c in choose("PERIODIC", candidates, period_days=30, seed=seeds[0])],
            ["k3"],
        )


class SelectionTests(SelectionCase):
    def test_a_random_program_selects_the_count_and_records_how(self):
        # AC-53 (1).
        old = self.sealed_kit("Old", days_ago=90)
        recent = self.sealed_kit("Recent", days_ago=2)
        other = self.sealed_kit("Other vehicle", self.vehicle_b, days_ago=10)
        program_id = self.program(select_count=2)
        report = self.run_job()
        self.assertEqual((report.selected, report.requested), (1, 2))
        selection = KitAuditSelection.objects.get()
        self.assertEqual(str(selection.program_id), program_id)
        self.assertEqual(selection.period_index, 0)
        self.assertRegex(selection.seed, r"^[0-9a-f]{32}$")
        weights = {c["id"]: c["weight_days"] for c in selection.candidates}
        self.assertEqual(weights, {old: 90, recent: 2, other: 10})
        self.assertEqual(len(selection.selected), 2)
        # The recorded inputs re-derive the result (KAUD-3).
        rederived = choose(
            "RANDOM", selection.candidates, period_days=30, seed=selection.seed, select_count=2
        )
        self.assertEqual(
            [{k: c[k] for k in ("subject", "id", "vehicle_id")} for c in rederived],
            selection.selected,
        )
        requests = self.requests()
        self.assertEqual({str(r.kit_id) for r in requests}, {c["id"] for c in selection.selected})
        for request in requests:
            self.assertIsNone(request.actor_user_id)
            self.assertEqual(request.actor_roles_at_time, [])
            self.assertEqual(request.audit_selection_id, selection.pk)
        receipt = CommandReceipt.objects.get(pk=selection.command_id)
        self.assertEqual(
            (receipt.service_identity, receipt.command_type, receipt.actor_user_id),
            ("worker.kit_audit_selection", "SEAL_AUDIT_SELECT", None),
        )
        notices = NotificationOutbox.objects.filter(event_type="seal_audit.selected")
        self.assertTrue(notices.filter(recipient_user=self.supervisor).exists())
        payload = notices.first().payload
        self.assertEqual(payload["program_id"], program_id)
        self.assertIn(payload["kit_id"], {c["id"] for c in selection.selected})

    def test_a_rerun_in_the_same_period_selects_nothing_more(self):
        self.sealed_kit("A", days_ago=40)
        self.program()
        self.run_job()
        again = self.run_job()
        self.assertEqual((again.selected, again.already), (0, 1))
        self.assertEqual(KitAuditSelection.objects.count(), 1)
        self.assertEqual(len(self.requests()), 1)

    def test_the_next_period_selects_again_but_never_an_outstanding_audit(self):
        # AC-53 (2): a kit with an outstanding audit is not selected again.
        first = self.sealed_kit("A", days_ago=40)
        self.program()
        self.run_job()
        self.clock.set(self.clock.now + timedelta(days=31))
        second = self.sealed_kit("B", days_ago=5)
        self.run_job()
        selections = list(KitAuditSelection.objects.order_by("period_index"))
        self.assertEqual([s.period_index for s in selections], [0, 1])
        self.assertEqual([c["id"] for c in selections[1].candidates], [second])
        self.assertNotIn(first, [c["id"] for c in selections[1].candidates])

    def test_reserve_out_of_service_exempt_unsealable_and_open_kits_are_not_candidates(self):
        # AC-53 (2) and (5).
        eligible = self.sealed_kit("Eligible", days_ago=40)
        # A sealed, sealable kit moved to stock (on no vehicle) is not a candidate.
        reserve = self.sealed_kit("Moved to stock", days_ago=40)
        record_kit_assignment(kit_id=reserve, active=True, **self.context(self.supervisor))
        oos = self.sealed_kit("On a vehicle out of service", self.vehicle_b, days_ago=40)
        set_vehicle_status(
            vehicle_id=str(self.vehicle_b.pk),
            status="OUT_OF_SERVICE",
            explanation="Synthetic repair",
            **self.context(self.supervisor),
        )
        exempt = self.sealed_kit("Exempt", days_ago=40)
        exempt_from_audits(kit_id=exempt, reason="Synthetic", days=2, **self.program_context())
        unsealable = self.defined_kit("Never designated", sealable=False)
        never_sealed = self.defined_kit("Designated, never sealed")
        opened = self.sealed_kit("Broken seal", days_ago=40)
        break_seal(
            vehicle_id=str(self.vehicle.pk),
            kit_id=opened,
            expected_tip_id=str(SealEvent.objects.get(kit_id=opened).pk),
            reason="Synthetic use",
            **self.context(self.crew),
        )
        self.program(mode="PERIODIC", select_count=None, period_days=7)
        self.run_job()
        selection = KitAuditSelection.objects.get()
        ids = [c["id"] for c in selection.candidates]
        self.assertEqual(ids, [eligible])
        for kit_id in (reserve, oos, exempt, unsealable, never_sealed, opened):
            self.assertNotIn(kit_id, ids)
        # The exemption ends at its time: from then the kit is a candidate (a later day).
        self.clock.set(self.clock.now + timedelta(days=7, hours=1))
        self.run_job()
        later = KitAuditSelection.objects.get(period_index=7)
        self.assertIn(exempt, [c["id"] for c in later.candidates])

    def test_min_days_and_periodic_due_rules(self):
        due = self.sealed_kit("Due", days_ago=20)
        fresh = self.sealed_kit("Fresh", days_ago=3)
        self.program(mode="PERIODIC", select_count=None, period_days=14, min_days=5)
        self.run_job()
        selection = KitAuditSelection.objects.get()
        self.assertEqual([c["id"] for c in selection.candidates], [due])
        self.assertEqual([c["id"] for c in selection.selected], [due])
        self.assertNotIn(fresh, [c["id"] for c in selection.candidates])

    def test_an_ended_program_selects_nothing(self):
        self.sealed_kit("A", days_ago=40)
        program_id = self.program()
        end_audit_program(program_id=program_id, **self.program_context())
        self.run_job()
        self.assertFalse(KitAuditSelection.objects.exists())

    def test_a_cabinet_program_requests_cabinet_audits(self):
        self.clock.set(self.clock.now - timedelta(days=10))
        self.sealable_cabinet()
        self.synthetic_reseal(slot_id=self.slot)
        self.clock.set(self.clock.now + timedelta(days=10))
        self.program(subject="CABINETS", kit_definition_id=None, select_count=5)
        self.run_job()
        selection = KitAuditSelection.objects.get()
        self.assertEqual(
            selection.selected,
            [{"subject": "slot", "id": self.slot, "vehicle_id": str(self.vehicle.pk)}],
        )
        [request] = self.requests()
        self.assertEqual((str(request.compartment_slot_id), request.kit_id), (self.slot, None))
        [state] = [
            s for s in subjects(str(self.org.pk), str(self.vehicle.pk)) if s["kind"] == "slot"
        ]
        self.assertEqual((state["state"], state["audit_source"]), ("AUDIT_PENDING", "PROGRAM"))

    def test_no_selection_and_no_outstanding_audit_changes_vehicle_status(self):
        # AC-53 (4), KAUD-8.
        self.sealed_kit("A", days_ago=40)
        self.program()
        before = VehicleStatusEvent.objects.count()
        self.run_job()
        self.clock.set(self.clock.now + timedelta(days=400))
        self.run_job()
        self.assertEqual(VehicleStatusEvent.objects.count(), before)

    def test_the_management_command_reports_each_organization(self):
        self.sealed_kit("A", days_ago=40)
        self.program()
        out = StringIO()
        call_command("select_kit_audits", "--dry-run", stdout=out)
        self.assertIn("dry_run", out.getvalue())
        self.assertFalse(KitAuditSelection.objects.exists())
        call_command("select_kit_audits", stdout=out)
        self.assertIn("selected=1 requested=1", out.getvalue())


class MovedKitStreamTests(SelectionCase):
    def test_a_moved_kit_keeps_its_seal_history_in_sequence_order(self):
        # A kit's seal history is global across vehicles (review of #652): sealed on the vehicle
        # with the larger id, then moved and resealed on the smaller, a vehicle-first ordering
        # would put the newer seal before the older one.
        first, second = sorted([self.vehicle, self.vehicle_b], key=lambda v: str(v.pk))
        kit_id = self.sealed_kit("Moved kit", second, days_ago=10)
        self.move(kit_id, first)
        newer = self.synthetic_reseal(vehicle=first, kit_id=kit_id)
        events = audit_selection._streams(str(self.org.pk), "kit_id", [kit_id])[("kit", kit_id)]
        sequences = [event.sequence for event in events]
        self.assertEqual(sequences, sorted(sequences))
        self.assertEqual(events[-1].pk, newer.pk)
        self.assertEqual(
            {str(event.vehicle_id) for event in events}, {str(first.pk), str(second.pk)}
        )
        # The candidate is weighed from the newer seal, on the kit's current vehicle.
        program = set_audit_program(
            subject="KIT_DEFINITION",
            kit_definition_id=self.definition,
            mode="RANDOM",
            period_days=30,
            select_count=1,
            **self.program_context(),
        )
        self.assertIsNotNone(program)
        found = {
            subject_id: (vehicle_id, weight)
            for _s, subject_id, vehicle_id, weight, _t in audit_selection.candidates_for(
                str(self.org.pk),
                audit_selection.latest_programs(str(self.org.pk))[
                    next(iter(audit_selection.latest_programs(str(self.org.pk))))
                ],
                self.clock.now,
            )
        }
        self.assertEqual(found[kit_id], (str(first.pk), 1))


class SelectedAuditEffectTests(SelectionCase):
    def setUp(self):
        super().setUp()
        self.kit_id = self.sealed_kit("Selected", days_ago=40)
        self.program()
        self.run_job()
        [self.request] = self.requests()

    def test_a_selected_audit_cannot_be_requested_again(self):
        # AC-53 (3) with a real seal is in FulfilmentTests.
        with self.assertRaisesMessage(SealError, "a full audit is already pending"):
            request_seal_audit(
                vehicle_id=str(self.vehicle.pk),
                kit_id=self.kit_id,
                expected_tip_id=str(self.request.pk),
                **self.context(self.supervisor),
            )

    def test_removing_the_designation_withdraws_the_audit(self):
        # AC-53 (5), KAUD-4.
        designate_kit_sealable(kit_id=self.kit_id, sealable=False, **self.context(self.supervisor))
        report = self.run_job()
        self.assertEqual(report.withdrawn, 1)
        withdrawn = SealEvent.objects.get(event_type="AUDIT_WITHDRAWN")
        self.assertEqual(withdrawn.audit_request_id, self.request.pk)
        self.assertEqual(withdrawn.reason, "no longer sealable")
        self.assertIsNone(withdrawn.actor_user_id)
        receipt = CommandReceipt.objects.get(pk=withdrawn.command_id)
        self.assertEqual(receipt.command_type, "SEAL_AUDIT_WITHDRAW")
        self.assertEqual(self.run_job().withdrawn, 0)
        events = list(SealEvent.objects.filter(kit_id=self.kit_id).order_by("sequence"))
        self.assertFalse(_event_state(events)[1])

    def test_the_database_refuses_a_withdrawal_while_the_kit_is_sealable(self):
        with self.assertRaises(CommandRefused):
            audit_selection._withdraw_one(str(self.org.pk), str(self.request.pk))
        self.assertFalse(SealEvent.objects.filter(event_type="AUDIT_WITHDRAWN").exists())
        with self.assertRaises(DatabaseError), transaction.atomic():
            key = f'["{self.request.pk}"]'
            receipt = append_receipt(
                organization=self.org,
                operation_id=str(
                    worker_operation_id(
                        str(self.org.pk), "worker.kit_audit_selection", "SEAL_AUDIT_WITHDRAW", key
                    )
                ),
                actor_user=None,
                service_identity="worker.kit_audit_selection",
                job_key=key,
                command_type="SEAL_AUDIT_WITHDRAW",
                request_digest="0" * 64,
                response_status=200,
                response_body={"code": "SYNTHETIC"},
                correlation_id=str(uuid4()),
            )
            SealEvent.objects.create(
                organization=self.org,
                vehicle=self.vehicle,
                kit_id=self.kit_id,
                sequence=self.request.sequence + 1,
                prior_event=self.request,
                event_type="AUDIT_WITHDRAWN",
                audit_request=self.request,
                reason="no longer sealable",
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=None,
                actor_roles_at_time=[],
            )

    def test_a_manual_audit_is_also_withdrawn_when_its_cabinet_stops_being_sealable(self):
        self.sealable_cabinet()
        seal = self.synthetic_reseal(slot_id=self.slot)
        manual = request_seal_audit(
            vehicle_id=str(self.vehicle.pk),
            slot_id=self.slot,
            expected_tip_id=str(seal.pk),
            **self.context(self.supervisor),
        )
        designate_compartment_sealable(
            vehicle_id=str(self.vehicle.pk),
            compartment_id=str(self.cabinet.pk),
            sealable=False,
            **self.context(self.supervisor),
        )
        self.run_job()
        withdrawn = SealEvent.objects.get(event_type="AUDIT_WITHDRAWN")
        self.assertEqual(str(withdrawn.audit_request_id), manual.body["event_id"])


class FulfilmentTests(SelectionCase):
    """AC-53 (3), KAUD-7, KAUD-9: a qualifying full inspection and reseal fulfils the audit."""

    def setUp(self):
        AuditCase.setUp(self)  # the reseal fixture keeps the clock near its start
        self.kit_id = self.defined_kit("Fulfilled")
        self.publish_schedule("test-0600")
        self.published_version(
            [
                self.spec(
                    self.kit_item,
                    kit_id=self.kit_id,
                    kind="QUANTITY",
                    expected_quantity=2,
                    allowed_outcomes=["PASSED", "FAILED"],
                )
            ]
        )
        self.bind(reconcile=False)
        self.assertEqual(self.generate().failures, [])
        self.clock.set(self.at(hours=5))

    def reseal(self, **extra):
        return reseal(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            marking="sample",
            inspected_attestation=True,
            written_attestation=True,
            observations=[
                {
                    "item_id": str(self.kit_item.pk),
                    "kit_id": self.kit_id,
                    "outcome": "PASSED",
                    "count": 2,
                    "expiration": None,
                    "measurement": None,
                }
            ],
            **extra,
        )

    def verify(self, tip_id):
        return verify_seal(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            marking="sample",
            attested=True,
            expected_tip_id=tip_id,
            **self.context(self.crew),
        )

    def break_and_reseal(self, tip_id):
        broken = break_seal(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            expected_tip_id=tip_id,
            reason="Synthetic full inspection",
            **self.context(self.crew),
        )
        start = self.context(self.crew)
        start_inspection(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            expected_tip_id=broken.body["event_id"],
            **start,
        )
        return self.reseal(
            expected_tip_id=broken.body["event_id"],
            start_operation_id=start["operation_id"],
            **self.context(self.crew),
        )

    def tip(self):
        return str(SealEvent.objects.filter(kit_id=self.kit_id).order_by("-sequence").first().pk)

    def test_a_selected_seal_cannot_substitute_until_fully_inspected(self):
        # AC-53 (3), KAUD-6: no grace period. Control: the same seal verifies before selection.
        sealed = self.reseal(**self.context(self.crew))
        self.assertEqual(self.verify(sealed.body["event_id"]).body["code"], "SEAL_SUBSTITUTED")
        self.program()
        self.run_job()
        [request] = self.requests()
        with self.assertRaisesMessage(SealError, "AUDIT_PENDING"):
            self.verify(str(request.pk))

    def test_a_designation_cycle_cannot_bring_back_a_withdrawn_audit_seal(self):
        # SEAL-10 (review of #608): select, designation off (the audit is withdrawn), on again:
        # the old seal is not relied on until a fresh full inspection and reseal.
        sealed = self.reseal(**self.context(self.crew))
        self.program()
        self.run_job()
        designate_kit_sealable(kit_id=self.kit_id, sealable=False, **self.context(self.supervisor))
        self.assertEqual(self.run_job().withdrawn, 1)
        designate_kit_sealable(kit_id=self.kit_id, sealable=True, **self.context(self.supervisor))
        with self.assertRaisesMessage(SealError, "SEAL_PREDATES_DESIGNATION"):
            self.verify(self.tip())
        [state] = [
            s for s in subjects(str(self.org.pk), str(self.vehicle.pk)) if s["id"] == self.kit_id
        ]
        self.assertEqual((state["state"], state["audit_pending"]), ("RESEAL_REQUIRED", False))
        # Not a candidate either: the next period selects nothing for it.
        self.clock.set(self.clock.now + timedelta(days=31))
        self.run_job()
        self.assertEqual(KitAuditSelection.objects.count(), 1)
        self.assertNotEqual(sealed.body["event_id"], self.tip())
        resealed = self.break_and_reseal(self.tip())
        self.assertEqual(self.verify(resealed.body["event_id"]).body["code"], "SEAL_SUBSTITUTED")

    def test_a_full_reseal_records_audit_fulfilled_and_notifies(self):
        self.reseal(**self.context(self.crew))
        self.program()
        self.run_job()
        [request] = self.requests()
        broken = break_seal(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            expected_tip_id=str(request.pk),
            reason="Selected audit",
            **self.context(self.crew),
        )
        start = self.context(self.crew)
        start_inspection(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            expected_tip_id=broken.body["event_id"],
            **start,
        )
        self.reseal(
            expected_tip_id=broken.body["event_id"],
            start_operation_id=start["operation_id"],
            **self.context(self.crew),
        )
        fulfilled = SealEvent.objects.get(event_type="AUDIT_FULFILLED")
        self.assertEqual(fulfilled.audit_request_id, request.pk)
        notices = NotificationOutbox.objects.filter(event_type="seal_audit.fulfilled")
        self.assertEqual({n.source_event_id for n in notices}, {fulfilled.pk})
        self.assertTrue(notices.filter(recipient_user=self.supervisor).exists())
        state = next(
            s for s in subjects(str(self.org.pk), str(self.vehicle.pk)) if s["id"] == self.kit_id
        )
        self.assertEqual((state["state"], state["audit_pending"]), ("SEALED", False))

    def test_a_manual_audit_fulfilment_sends_no_program_notice(self):
        sealed = self.reseal(**self.context(self.crew))
        request = request_seal_audit(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            expected_tip_id=sealed.body["event_id"],
            **self.context(self.supervisor),
        )
        broken = break_seal(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            expected_tip_id=request.body["event_id"],
            reason="Manual audit",
            **self.context(self.crew),
        )
        start = self.context(self.crew)
        start_inspection(
            vehicle_id=str(self.vehicle.pk),
            kit_id=self.kit_id,
            expected_tip_id=broken.body["event_id"],
            **start,
        )
        self.reseal(
            expected_tip_id=broken.body["event_id"],
            start_operation_id=start["operation_id"],
            **self.context(self.crew),
        )
        self.assertTrue(SealEvent.objects.filter(event_type="AUDIT_FULFILLED").exists())
        self.assertFalse(
            NotificationOutbox.objects.filter(event_type="seal_audit.fulfilled").exists()
        )


class PeriodTests(SelectionCase):
    """Review of #608: periods never change meaning, and PERIODIC is evaluated daily."""

    def test_a_period_change_is_refused_and_the_next_selection_is_unaffected(self):
        self.sealed_kit("A", days_ago=40)
        program_id = self.program()
        with self.assertRaisesMessage(CommandRefused, "start a new program for a different"):
            self.program(program_id=program_id, period_days=7)
        self.clock.set(self.clock.now + timedelta(days=31))
        self.run_job()
        [selection] = KitAuditSelection.objects.all()
        self.assertEqual(selection.period_index, 1)
        self.assertEqual(selection.period_end - selection.period_start, timedelta(days=30))

    def test_periodic_selects_within_a_day_of_the_period_after_reseal(self):
        # KAUD-1: a kit resealed one day after a period starts is selected within N + 1 days.
        self.program(mode="PERIODIC", select_count=None, period_days=7)
        start = self.clock.now
        self.clock.set(start + timedelta(days=1))
        kit_id = self.sealed_kit("Resealed after the period began")
        self.clock.set(start + timedelta(days=7, hours=23))  # resealed 6 days 23 hours ago
        report = self.run_job()
        self.assertEqual((report.selected, report.idle), (0, 1))
        self.assertFalse(KitAuditSelection.objects.exists())  # nothing to select: no row
        self.clock.set(start + timedelta(days=8, hours=1))
        self.assertEqual(self.run_job().requested, 1)
        selection = KitAuditSelection.objects.get()
        self.assertEqual([c["id"] for c in selection.selected], [kit_id])
        self.assertEqual(selection.period_index, 8)
        self.assertEqual(selection.period_end - selection.period_start, timedelta(days=1))
        # Once a day at most: a later run the same day replays nothing.
        self.assertEqual(self.run_job().already, 1)


class ReliedSealTests(SelectionCase):
    def test_a_cabinet_seal_from_before_its_current_designation_is_not_relied_on(self):
        # CAB-7 (review of #608): designation off and on again.
        self.clock.set(self.clock.now - timedelta(days=10))
        self.sealable_cabinet()
        self.synthetic_reseal(slot_id=self.slot)
        self.clock.set(self.clock.now + timedelta(days=10))
        for sealable in (False, True):
            designate_compartment_sealable(
                vehicle_id=str(self.vehicle.pk),
                compartment_id=str(self.cabinet.pk),
                sealable=sealable,
                **self.context(self.supervisor),
            )
        [state] = [
            s for s in subjects(str(self.org.pk), str(self.vehicle.pk)) if s["kind"] == "slot"
        ]
        self.assertEqual(state["state"], "RESEAL_REQUIRED")
        with self.assertRaisesMessage(SealError, "SEAL_PREDATES_DESIGNATION"):
            verify_seal(
                vehicle_id=str(self.vehicle.pk),
                slot_id=self.slot,
                marking="synthetic-seal",
                attested=True,
                expected_tip_id=state["tip_id"],
                **self.context(self.crew),
            )
        self.program(subject="CABINETS", kit_definition_id=None, select_count=5)
        self.assertEqual(self.run_job().idle, 1)
        self.assertFalse(KitAuditSelection.objects.exists())
        # A fresh seal under the current designation is a candidate again.
        self.synthetic_reseal(slot_id=self.slot)
        self.assertEqual(self.run_job().requested, 1)

    def test_reliance_is_judged_per_vehicle_when_vehicles_are_read_together(self):
        # Both vehicles have a cabinet in the same stable slot. Restarting the designation on
        # one must not mark the other's seal as not relied on when Home reads them together
        # (subjects_by_vehicle, issue #609, after the rebase of #652).
        self.clock.set(self.clock.now - timedelta(days=10))
        for vehicle in (self.vehicle, self.vehicle_b):
            self.sealable_cabinet(vehicle)
            self.synthetic_reseal(vehicle=vehicle, slot_id=self.slot)
        self.clock.set(self.clock.now + timedelta(days=10))
        for sealable in (False, True):
            designate_compartment_sealable(
                vehicle_id=str(self.vehicle_b.pk),
                compartment_id=str(self.cabinet_b.pk),
                sealable=sealable,
                **self.context(self.supervisor),
            )
        both = subjects_by_vehicle(str(self.org.pk), [self.vehicle, self.vehicle_b])
        states = {
            vehicle_id: [row["state"] for row in rows if row["kind"] == "slot"]
            for vehicle_id, rows in both.items()
        }
        self.assertEqual(
            states,
            {str(self.vehicle.pk): ["SEALED"], str(self.vehicle_b.pk): ["RESEAL_REQUIRED"]},
        )
        # The same as each vehicle read alone.
        for vehicle in (self.vehicle, self.vehicle_b):
            self.assertEqual(subjects(str(self.org.pk), str(vehicle.pk)), both[str(vehicle.pk)])


class JobIsolationTests(SelectionCase):
    def test_one_failing_program_does_not_stop_the_others(self):
        self.sealed_kit("A", days_ago=40)
        broken = self.program(subject="CABINETS", kit_definition_id=None)
        self.program()
        real = audit_selection.candidates_for

        def candidates(organization_id, program, now, **kwargs):
            if str(program.program_id) == broken:
                raise RuntimeError("synthetic failure")
            return real(organization_id, program, now, **kwargs)

        with patch.object(audit_selection, "candidates_for", side_effect=candidates):
            dry = select_audits(str(self.org.pk), dry_run=True)
            self.assertEqual((dry.errors, len(dry.periods)), (1, 1))
            report = self.run_job()
        self.assertEqual((report.errors, report.requested), (1, 1))

    def test_one_failing_organization_does_not_stop_the_job(self):
        out = StringIO()
        with (
            patch(
                "cya.seals.management.commands.select_kit_audits.select_audits",
                side_effect=RuntimeError("synthetic failure"),
            ),
            self.assertRaises(CommandError),
        ):
            call_command("select_kit_audits", stdout=out)
        self.assertIn("KIT_AUDIT_ORGANIZATION_FAILED", out.getvalue())


class WithdrawalSweepTests(SelectionCase):
    def manual(self, kit_id):
        tip = SealEvent.objects.filter(kit_id=kit_id).order_by("-sequence").first()
        return request_seal_audit(
            vehicle_id=str(self.vehicle.pk),
            kit_id=kit_id,
            expected_tip_id=str(tip.pk),
            **self.context(self.supervisor),
        ).body["event_id"]

    def test_sealable_requests_never_hide_an_unsealable_one(self):
        # Review of #608: the sweep finds unsealable subjects in SQL and pages past refusals.
        kept = [self.manual(self.sealed_kit(f"Kept {n}", days_ago=5)) for n in range(3)]
        gone = [self.sealed_kit(f"Gone {n}", days_ago=5) for n in range(2)]
        requests = [self.manual(kit_id) for kit_id in gone]
        for kit_id in gone:
            designate_kit_sealable(kit_id=kit_id, sealable=False, **self.context(self.supervisor))
        found = {
            str(r.pk)
            for r in audit_selection.withdrawable_requests(str(self.org.pk), self.clock.now)
        }
        self.assertEqual(found, set(requests))
        with patch.object(audit_selection, "SWEEP_PAGE", 1):
            self.assertEqual(self.run_job().withdrawn, 2)
        withdrawn = SealEvent.objects.filter(event_type="AUDIT_WITHDRAWN")
        self.assertEqual({str(e.audit_request_id) for e in withdrawn}, set(requests))
        self.assertFalse(withdrawn.filter(audit_request_id__in=kept).exists())


class SelectionDatabaseRuleTests(SelectionCase):
    """The database's own rules for the worker's rows (review of #608)."""

    def setUp(self):
        super().setUp()
        self.kit_id = self.sealed_kit("Selected", days_ago=40)
        self.program_id = self.program()
        self.run_job()
        [self.request] = self.requests()
        self.selection = KitAuditSelection.objects.get()

    def receipt(self, command, *, person=None, service=audit_selection.SERVICE):
        key = f'["{uuid4()}"]'
        extra = {}
        if person is None:
            extra = {
                "service_identity": service,
                "job_key": key,
                "operation_id": str(worker_operation_id(str(self.org.pk), service, command, key)),
            }
        return append_receipt(
            organization=self.org,
            operation_id=extra.pop("operation_id", str(uuid4())),
            actor_user=person,
            command_type=command,
            request_digest="0" * 64,
            response_status=200,
            response_body={"code": "SYNTHETIC"},
            correlation_id=str(uuid4()),
            **extra,
        )

    def event(self, receipt, event_type, **fields):
        tip = SealEvent.objects.filter(kit_id=self.kit_id).order_by("-sequence").first()
        return SealEvent.objects.create(
            organization=self.org,
            vehicle=self.vehicle,
            kit_id=self.kit_id,
            sequence=tip.sequence + 1,
            prior_event=tip,
            event_type=event_type,
            command=receipt,
            recorded_at=receipt.recorded_at,
            actor_user=receipt.actor_user,
            actor_roles_at_time=["SUPERVISOR"] if receipt.actor_user else [],
            **fields,
        )

    def selection_row(self, receipt, **fields):
        program = self.selection.program_revision
        values = {
            "program_revision": program,
            "period_index": 1,
            "period_start": self.selection.period_start + timedelta(days=30),
            "period_end": self.selection.period_end + timedelta(days=30),
        }
        values.update(fields)
        return KitAuditSelection.objects.create(
            organization=self.org,
            program_id=self.program_id,
            seed="0" * 32,
            candidates=[],
            selected=[],
            command=receipt,
            recorded_at=receipt.recorded_at,
            actor_user=receipt.actor_user,
            **values,
        )

    def test_worker_attribution(self):
        designate_kit_sealable(kit_id=self.kit_id, sealable=False, **self.context(self.supervisor))
        with self.assertRaisesMessage(DatabaseError, "seal event worker attribution mismatch"):
            with transaction.atomic():
                receipt = self.receipt("SEAL_AUDIT_WITHDRAW", service="worker.synthetic")
                self.event(
                    receipt,
                    "AUDIT_WITHDRAWN",
                    audit_request=self.request,
                    reason="no longer sealable",
                )
        designate_kit_sealable(kit_id=self.kit_id, sealable=True, **self.context(self.supervisor))
        with self.assertRaisesMessage(DatabaseError, "seal event worker attribution mismatch"):
            with transaction.atomic():
                receipt = self.receipt("SEAL_AUDIT_SELECT", person=self.supervisor)
                self.event(receipt, "AUDIT_REQUEST", audit_selection=self.selection)

    def test_a_request_names_a_selection_of_its_own_command(self):
        self.clock.set(self.clock.now + timedelta(days=31))
        with self.assertRaisesMessage(DatabaseError, "seal audit selection mismatch"):
            with transaction.atomic():
                receipt = self.receipt("SEAL_AUDIT_SELECT")
                self.event(receipt, "AUDIT_REQUEST", audit_selection=self.selection)

    def test_selection_rows(self):
        self.clock.set(self.clock.now + timedelta(days=31))
        with (
            self.assertRaisesMessage(
                DatabaseError, "kit audit selection receipt attribution mismatch"
            ),
            transaction.atomic(),
        ):
            self.selection_row(self.receipt("SEAL_AUDIT_SELECT", person=self.supervisor))
        with self.assertRaisesMessage(DatabaseError, "kit audit selection period mismatch"):
            with transaction.atomic():
                self.selection_row(self.receipt("SEAL_AUDIT_SELECT"), period_index=2)
        first = self.selection.program_revision
        self.program(program_id=self.program_id, select_count=2)
        with (
            self.assertRaisesMessage(
                DatabaseError, "kit audit selection must use the program revision in force"
            ),
            transaction.atomic(),
        ):
            self.selection_row(self.receipt("SEAL_AUDIT_SELECT"), program_revision=first)

    def test_a_second_withdrawal_is_refused(self):
        designate_kit_sealable(kit_id=self.kit_id, sealable=False, **self.context(self.supervisor))
        self.assertEqual(self.run_job().withdrawn, 1)
        with (
            self.assertRaisesMessage(
                DatabaseError, "seal audit withdrawal must end the pending request"
            ),
            transaction.atomic(),
        ):
            self.event(
                self.receipt("SEAL_AUDIT_WITHDRAW"),
                "AUDIT_WITHDRAWN",
                audit_request=self.request,
                reason="no longer sealable",
            )
