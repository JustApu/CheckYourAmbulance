"""The audit-selection job (SPEC 18.0.0 KAUD-2 to KAUD-9, AC-53; issue #608)."""

import random
from collections import Counter
from datetime import timedelta
from io import StringIO
from uuid import uuid4

from django.core.management import call_command
from django.db import DatabaseError, transaction

from cya.core.audit_commands import CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import CommandReceipt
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
from cya.seals.readers import subjects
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
        reserve = self.defined_kit("Reserve", reserve=True, sealable=False)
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
        # The exemption ends at its time: from then the kit is a candidate (next period).
        self.clock.set(self.clock.now + timedelta(days=7, hours=1))
        self.run_job()
        later = KitAuditSelection.objects.get(period_index=1)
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


class SelectedAuditEffectTests(SelectionCase):
    def setUp(self):
        super().setUp()
        self.kit_id = self.sealed_kit("Selected", days_ago=40)
        self.program()
        self.run_job()
        [self.request] = self.requests()

    def test_the_seal_cannot_substitute_from_selection(self):
        # AC-53 (3), KAUD-6: no grace period.
        with self.assertRaises(SealError):
            verify_seal(
                vehicle_id=str(self.vehicle.pk),
                kit_id=self.kit_id,
                marking="synthetic-seal",
                attested=True,
                expected_tip_id=str(self.request.pk),
                **self.context(self.crew),
            )
        with self.assertRaises(SealError):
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
