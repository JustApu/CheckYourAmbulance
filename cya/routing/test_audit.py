"""The routing audit log, its outbox and record_change (SPEC 9.0.0 TEN-9; issue #368)."""

import io
import json
import threading
import uuid
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connections, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from cya.core.audit_schema import inspect_routing_audit_guards
from cya.routing import audit
from cya.routing.audit import (
    AGENCY_SNAPSHOT_BYTES,
    NotDeliverable,
    OperationConflict,
    RoutingActor,
    agency_audit_row,
    record_change,
    request_digest,
)
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    AppendOnly,
    RoutingAuditDelivery,
    RoutingAuditEvent,
    RoutingAuditOutbox,
)
from cya.routing.names import database_name
from cya.routing.tests import RoutingAuditCleanup
from tools.audit_enforcement import ROUTING_APPEND_ONLY, append_only_triggers

ADMIN = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
TARGET = ("system_admin", "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a6c")


def new_op():
    return str(uuid.uuid4())


class DigestTests(SimpleTestCase):
    def digest(self, **changes):
        fields = {
            "actor": RoutingActor.system_admin(ADMIN),
            "action": "SYSTEM_ADMIN_DEACTIVATE",
            "target": TARGET,
            "agency": None,
            "new": {"active": False},
            "outcome": "SUCCEEDED",
            "reason_code": None,
        }
        fields.update(changes)
        return request_digest(**fields)

    def test_the_digest_is_stable_and_ignores_key_order(self):
        self.assertEqual(self.digest(), self.digest())
        self.assertEqual(self.digest(new={"a": 1, "b": 2}), self.digest(new={"b": 2, "a": 1}))
        self.assertRegex(self.digest(), r"^[0-9a-f]{64}$")

    def test_every_request_field_changes_the_digest(self):
        base = self.digest()
        for changes in (
            {"actor": RoutingActor.operator("ops: restore drill")},
            {"actor": RoutingActor.system_admin(ADMIN, "other label")},
            {"action": "SYSTEM_ADMIN_ACTIVATE"},
            {"target": ("system_admin", ADMIN)},
            {"target": None},
            {"agency": ADMIN},
            {"new": {"active": True}},
            {"outcome": "DENIED"},
            {"reason_code": "NOT_ALLOWED"},
        ):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.digest(**changes), base)

    def test_actors_are_validated(self):
        with self.assertRaises(ValueError):
            RoutingActor(RoutingAuditEvent.SYSTEM_ADMIN)  # no id
        with self.assertRaises(ValueError):
            RoutingActor(RoutingAuditEvent.OPERATOR, ADMIN)  # an operator has no id
        with self.assertRaises(ValueError):
            RoutingActor("ROOT")
        with self.assertRaises(ValueError):
            RoutingActor.system_admin("not-a-uuid")
        with self.assertRaises(ValueError):
            RoutingActor.operator("x" * 201)


AGENCY = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4b01"
AGENCY_2 = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4b02"


def make_agency(agency_id, name="Agency audit synthetic"):
    return Agency.objects.create(id=agency_id, name=name, database_name=database_name(agency_id))


class RoutingAuditCase(RoutingAuditCleanup, TransactionTestCase):
    # The audit tables refuse DELETE, so they are truncated before each test's flush.
    databases = {"default", "routing"}

    def events(self):
        return list(RoutingAuditEvent.objects.order_by("recorded_at"))

    def record(self, operation_id, *, apply=None, **changes):
        fields = {
            "operation_id": operation_id,
            "actor": RoutingActor.system_admin(ADMIN),
            "action": "SYSTEM_ADMIN_DEACTIVATE",
            "target": TARGET,
            "prior": {"active": True},
            "new": {"active": False},
            "apply": apply,
        }
        fields.update(changes)
        with transaction.atomic(using=ROUTING_ALIAS):
            return record_change(**fields)


class RecordChangeTests(RoutingAuditCase):
    def test_the_event_is_recorded_and_the_change_applied_once(self):
        applied = []
        op = new_op()
        result = self.record(op, apply=lambda: applied.append(1))
        self.assertFalse(result.replayed)
        self.assertEqual(applied, [1])
        [event] = self.events()
        self.assertEqual(event.pk, result.event.pk)
        self.assertEqual(event.operation_id, op)
        self.assertEqual(event.actor_kind, "SYSTEM_ADMIN")
        self.assertEqual(event.actor_id, ADMIN)
        self.assertEqual((event.target_type, event.target_id), TARGET)
        self.assertIsNone(event.agency_id)
        self.assertEqual(event.outcome, "SUCCEEDED")
        self.assertEqual(event.prior_snapshot, {"active": True})
        self.assertEqual(event.new_snapshot, {"active": False})
        self.assertRegex(event.request_digest, r"^[0-9a-f]{64}$")

    def test_an_identical_retry_returns_the_first_event_and_applies_nothing(self):
        applied = []
        op = new_op()
        first = self.record(op, apply=lambda: applied.append("first"))
        # The retry reads the state its first attempt changed: prior differs, the request does not.
        again = self.record(op, apply=lambda: applied.append("retry"), prior={"active": False})
        self.assertTrue(again.replayed)
        self.assertEqual(again.event.pk, first.event.pk)
        self.assertEqual(again.event.prior_snapshot, {"active": True})
        self.assertEqual(applied, ["first"])
        self.assertEqual(len(self.events()), 1)

    def test_a_different_request_with_the_same_operation_id_is_refused(self):
        op = new_op()
        self.record(op)
        applied = []
        for changes in (
            {"actor": RoutingActor.operator("ops")},
            {"action": "SYSTEM_ADMIN_ACTIVATE"},
            {"target": ("system_admin", ADMIN)},
            {"new": {"active": True}},
            {"outcome": "DENIED", "reason_code": "NOT_ALLOWED"},
        ):
            with self.subTest(changes=changes), self.assertRaises(OperationConflict):
                self.record(op, apply=lambda: applied.append(1), **changes)
        self.assertEqual(applied, [])
        self.assertEqual(len(self.events()), 1)

    def test_an_exception_in_apply_leaves_no_event(self):
        def fail():
            raise ZeroDivisionError

        with self.assertRaises(ZeroDivisionError):
            self.record(new_op(), apply=fail)
        self.assertEqual(self.events(), [])

    def test_a_failure_after_record_change_rolls_back_the_event(self):
        with self.assertRaises(ZeroDivisionError), transaction.atomic(using=ROUTING_ALIAS):
            record_change(
                operation_id=new_op(),
                actor=RoutingActor.operator("ops"),
                action="AGENCY_RENAME",
                target=None,
                prior=None,
                new=None,
            )
            raise ZeroDivisionError
        self.assertEqual(self.events(), [])

    def test_a_duplicate_leaves_the_callers_transaction_usable(self):
        op = new_op()
        self.record(op)
        with transaction.atomic(using=ROUTING_ALIAS):
            replay = record_change(
                operation_id=op,
                actor=RoutingActor.system_admin(ADMIN),
                action="SYSTEM_ADMIN_DEACTIVATE",
                target=TARGET,
                prior=None,
                new={"active": False},
            )
            other = record_change(
                operation_id=new_op(),
                actor=RoutingActor.anonymous(),
                action="SIGN_IN",
                target=None,
                prior=None,
                new=None,
                outcome="DENIED",
                reason_code="NOT_A_SYSTEM_ADMIN",
            )
        self.assertTrue(replay.replayed)
        self.assertFalse(other.replayed)
        self.assertEqual(len(self.events()), 2)

    def test_it_is_refused_outside_a_routing_transaction(self):
        with self.assertRaisesRegex(RuntimeError, "routing transaction"):
            record_change(
                operation_id=new_op(),
                actor=RoutingActor.operator("ops"),
                action="AGENCY_RENAME",
                target=None,
                prior=None,
                new=None,
            )
        self.assertEqual(self.events(), [])

    def test_an_event_without_an_agency_has_no_outbox_row(self):
        self.record(new_op())
        self.assertFalse(RoutingAuditOutbox.objects.exists())

    def test_malformed_requests_are_refused_before_any_write(self):
        for changes in (
            {"operation_id": "not-a-uuid"},
            {"operation_id": new_op().upper()},
            {"action": "deactivate"},
            {"outcome": "ok"},
            {"reason_code": "bad code"},
            {"target": ("System Admin", ADMIN)},
            {"target": ("system_admin", "nope")},
            {"new": {"value": float("nan")}},
            {"new": {"value": object()}},
        ):
            fields = {"operation_id": new_op(), **changes}
            with self.subTest(changes=changes), self.assertRaises((ValueError, TypeError)):
                self.record(**fields)
        with self.assertRaises(TypeError):
            self.record(new_op(), actor="admin")
        with self.assertRaises(TypeError):
            self.record(new_op(), apply="not callable")
        self.assertEqual(self.events(), [])

    def test_only_the_operation_key_is_treated_as_a_retry(self):
        error = mock.Mock(spec=[])
        self.assertFalse(audit._duplicate_operation(error))
        from django.db import IntegrityError

        self.assertTrue(
            audit._duplicate_operation(
                IntegrityError(1062, "Duplicate entry 'x' for key 'routing_audit_operation'")
            )
        )
        self.assertFalse(
            audit._duplicate_operation(
                IntegrityError(1062, "Duplicate entry 'x' for key 'PRIMARY'")
            )
        )


class AgencyEventTests(RoutingAuditCase):
    """An event that affects an agency is queued for that agency's audit log (part B)."""

    def setUp(self):
        make_agency(AGENCY)

    def record_for_agency(self, operation_id, *, apply=None, **changes):
        return self.record(operation_id, apply=apply, agency=AGENCY, **changes)

    def test_the_event_the_change_and_the_outbox_row_commit_together(self):
        applied = []
        result = self.record_for_agency(new_op(), apply=lambda: applied.append(1))
        self.assertEqual(applied, [1])
        [outbox] = RoutingAuditOutbox.objects.all()
        self.assertEqual(outbox.event_id, result.event.pk)
        self.assertEqual(outbox.agency_id, AGENCY)
        self.assertEqual(outbox.created_at, result.event.recorded_at)
        self.assertEqual(result.event.agency_id, AGENCY)
        self.assertFalse(RoutingAuditDelivery.objects.exists())

    def test_an_identical_retry_writes_no_second_outbox_row(self):
        op = new_op()
        self.record_for_agency(op)
        again = self.record_for_agency(op, apply=lambda: self.fail("applied twice"))
        self.assertTrue(again.replayed)
        self.assertEqual(RoutingAuditOutbox.objects.count(), 1)
        self.assertEqual(len(self.events()), 1)

    def test_a_retry_naming_another_agency_is_a_conflict(self):
        make_agency(AGENCY_2, "Agency audit synthetic 2")
        op = new_op()
        self.record_for_agency(op)
        with self.assertRaises(OperationConflict):
            self.record(op, agency=AGENCY_2)
        with self.assertRaises(OperationConflict):
            self.record(op)  # no agency
        self.assertEqual(RoutingAuditOutbox.objects.count(), 1)

    def test_a_failure_in_apply_or_after_it_leaves_no_event_and_no_outbox_row(self):
        def fail():
            raise ZeroDivisionError

        with self.assertRaises(ZeroDivisionError):
            self.record_for_agency(new_op(), apply=fail)
        with self.assertRaises(ZeroDivisionError), transaction.atomic(using=ROUTING_ALIAS):
            record_change(
                operation_id=new_op(),
                actor=RoutingActor.operator("ops"),
                action="AGENCY_RENAME",
                target=("agency", AGENCY),
                agency=AGENCY,
                prior=None,
                new=None,
            )
            raise ZeroDivisionError
        self.assertEqual(self.events(), [])
        self.assertFalse(RoutingAuditOutbox.objects.exists())

    def test_a_failed_outbox_insert_rolls_back_the_change_and_the_event(self):
        applied = []
        with (
            mock.patch.object(RoutingAuditOutbox, "save", side_effect=DatabaseError("outbox")),
            self.assertRaises(DatabaseError),
        ):
            self.record_for_agency(new_op(), apply=lambda: applied.append(1))
        self.assertEqual(self.events(), [])
        self.assertFalse(RoutingAuditOutbox.objects.exists())

    def test_an_unknown_agency_is_refused(self):
        with self.assertRaises(DatabaseError):
            self.record(new_op(), agency=AGENCY_2)
        self.assertEqual(self.events(), [])

    def test_an_event_the_agency_log_would_refuse_is_not_recorded(self):
        for changes in (
            {"outcome": "PARTIAL"},  # not an agency outcome
            {"outcome": "DENIED"},  # without a reason code
            {"operation_id": "0190a1b2-c3d4-0e5f-8a9b-0c1d2e3f4a5b"},  # version 0
            {"correlation_id": "0190a1b2-c3d4-7e5f-0a9b-0c1d2e3f4a5b"},  # not the RFC variant
        ):
            fields = {"operation_id": new_op(), **changes}
            with self.subTest(changes=changes), self.assertRaises(NotDeliverable):
                self.record_for_agency(**fields)
        self.assertEqual(self.events(), [])
        self.assertFalse(RoutingAuditOutbox.objects.exists())

    def test_the_agency_snapshot_limit_is_checked_at_its_boundary(self):
        """The wrapped snapshot may be exactly AGENCY_SNAPSHOT_BYTES, and not one byte more."""
        size = len(json.dumps(self.agency_row(new={"pad": ""})["new_snapshot"]).encode())
        fill = AGENCY_SNAPSHOT_BYTES - size
        self.record_for_agency(new_op(), new={"pad": "x" * fill})
        with self.assertRaisesRegex(NotDeliverable, "too large"):
            self.record_for_agency(new_op(), new={"pad": "x" * (fill + 1)})
        with self.assertRaisesRegex(NotDeliverable, "too large"):
            self.record_for_agency(new_op(), prior={"pad": "x" * AGENCY_SNAPSHOT_BYTES})
        self.assertEqual(RoutingAuditOutbox.objects.count(), 1)

    def agency_row(self, **changes):
        fields = {
            "operation_id": new_op(),
            "correlation_id": new_op(),
            "actor_kind": "SYSTEM_ADMIN",
            "actor_id": ADMIN,
            "actor_label": "",
            "action": "SYSTEM_ADMIN_DEACTIVATE",
            "target_type": TARGET[0],
            "target_id": TARGET[1],
            "agency_id": AGENCY,
            "outcome": "SUCCEEDED",
            "prior_snapshot": {"active": True},
            "new_snapshot": changes.pop("new", {"active": False}),
        }
        fields.update(changes)
        return agency_audit_row(RoutingAuditEvent(**fields))

    def test_the_agency_row_is_built_from_the_event(self):
        event = self.record_for_agency(new_op(), reason_code=None).event
        row = agency_audit_row(event)
        self.assertEqual(row["id"], event.pk)
        self.assertEqual(row["organization_id"], AGENCY)
        self.assertEqual((row["target_type"], row["target_id"]), ("ORGANIZATION", AGENCY))
        self.assertEqual(row["request_attempt_id"], event.operation_id)
        self.assertEqual(row["job_key"], f"routing-audit:{event.operation_id}")
        self.assertEqual(row["service_identity"], "routing-audit")
        self.assertIsNone(row["actor_user_id"])
        self.assertEqual(row["roles_at_time"], [])
        self.assertEqual(
            row["new_snapshot"],
            {
                "schema_version": 1,
                "values": {
                    "actor": {"kind": "SYSTEM_ADMIN", "id": ADMIN, "label": ""},
                    "target": {"type": TARGET[0], "id": TARGET[1]},
                    "state": {"active": False},
                },
            },
        )
        self.assertEqual(
            row["prior_snapshot"], {"schema_version": 1, "values": {"state": {"active": True}}}
        )
        self.assertIsNone(self.agency_row(prior_snapshot=None)["prior_snapshot"])
        self.assertIsNone(
            self.agency_row(target_type=None, target_id=None)["new_snapshot"]["values"]["target"]
        )

    def test_the_outbox_names_only_its_events_agency(self):
        make_agency(AGENCY_2, "Agency audit synthetic 2")
        event = self.record_for_agency(new_op()).event
        unqueued = self.record(new_op()).event
        for event_id, agency_id in ((event.pk, AGENCY_2), (unqueued.pk, AGENCY)):
            with self.subTest(event=event_id), self.assertRaises(DatabaseError) as caught:
                with transaction.atomic(using=ROUTING_ALIAS):
                    RoutingAuditOutbox(
                        event_id=event_id, agency_id=agency_id, created_at=event.recorded_at
                    ).save(using=ROUTING_ALIAS)
            self.assertIn("outbox agency mismatch", str(caught.exception))
        self.assertEqual(RoutingAuditOutbox.objects.count(), 1)


class ConcurrentRetryTests(RoutingAuditCase):
    def test_two_concurrent_identical_calls_apply_once(self):
        """The second insert waits on the unique key until the first commits, then replays."""
        op = new_op()
        applied = []
        first_recorded = threading.Event()
        release_first = threading.Event()
        results, errors = {}, []

        def run(name, before_commit):
            try:
                with transaction.atomic(using=ROUTING_ALIAS):
                    results[name] = record_change(
                        operation_id=op,
                        actor=RoutingActor.system_admin(ADMIN),
                        action="SYSTEM_ADMIN_DEACTIVATE",
                        target=TARGET,
                        prior={"active": True},
                        new={"active": False},
                        apply=lambda: applied.append(name),
                    )
                    before_commit()
            except Exception as error:  # reported below
                errors.append(error)
            finally:
                connections.close_all()

        def hold():
            first_recorded.set()
            self.assertTrue(release_first.wait(30))

        first = threading.Thread(target=run, args=("first", hold))
        first.start()
        self.assertTrue(first_recorded.wait(30))
        second = threading.Thread(target=run, args=("second", lambda: None))
        second.start()
        second.join(1)
        self.assertTrue(second.is_alive(), "the second call should wait on the first's key")
        release_first.set()
        first.join(30)
        second.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(applied, ["first"])
        self.assertFalse(results["first"].replayed)
        self.assertTrue(results["second"].replayed)
        self.assertEqual(results["second"].event.pk, results["first"].event.pk)
        self.assertEqual(len(self.events()), 1)


class AppendOnlyTests(RoutingAuditCase):
    def setUp(self):
        make_agency(AGENCY)
        self.event = self.record(new_op(), agency=AGENCY).event
        self.outbox = RoutingAuditOutbox.objects.get()
        self.delivery = RoutingAuditDelivery.objects.create(
            outbox=self.outbox, delivered_at=self.event.recorded_at
        )

    def test_the_outbox_and_delivery_models_refuse_a_change_or_a_delete(self):
        for row, model in (
            (self.outbox, RoutingAuditOutbox),
            (self.delivery, RoutingAuditDelivery),
        ):
            with self.subTest(model=model.__name__):
                with self.assertRaises(AppendOnly):
                    row.save()
                with self.assertRaises(AppendOnly):
                    row.delete()
                with self.assertRaises(AppendOnly):
                    model.objects.all().delete()
                with self.assertRaises(AppendOnly):
                    model.objects.update(id=new_op())

    def test_a_second_delivery_record_is_refused(self):
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            RoutingAuditDelivery.objects.create(
                outbox=self.outbox, delivered_at=self.event.recorded_at
            )
        self.assertEqual(RoutingAuditDelivery.objects.count(), 1)

    def test_the_model_refuses_a_change_or_a_delete(self):
        self.event.outcome = "FAILED"
        with self.assertRaises(AppendOnly):
            self.event.save()
        with self.assertRaises(AppendOnly):
            self.event.delete()
        for operation in (
            lambda: RoutingAuditEvent.objects.update(outcome="FAILED"),
            lambda: RoutingAuditEvent.objects.all().delete(),
            lambda: RoutingAuditEvent.objects.bulk_update([self.event], ["outcome"]),
        ):
            with self.assertRaises(AppendOnly):
                operation()
        self.assertEqual(RoutingAuditEvent.objects.get().outcome, "SUCCEEDED")

    def test_the_triggers_refuse_the_schema_owner(self):
        for sql in (
            "UPDATE routing_audit_event SET outcome = 'FAILED'",
            "DELETE FROM routing_audit_event",
            "UPDATE routing_audit_outbox SET created_at = created_at",
            "DELETE FROM routing_audit_outbox",
            "UPDATE routing_audit_delivery SET delivered_at = delivered_at",
            "DELETE FROM routing_audit_delivery",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(DatabaseError) as caught:
                    with transaction.atomic(using=ROUTING_ALIAS):
                        with connections[ROUTING_ALIAS].cursor() as cursor:
                            cursor.execute(sql)
                self.assertEqual(caught.exception.args[0], 1644)
                self.assertIn("append-only table", str(caught.exception))
        self.assertEqual(RoutingAuditEvent.objects.get().outcome, "SUCCEEDED")
        self.assertEqual(RoutingAuditDelivery.objects.count(), 1)

    def test_the_database_refuses_malformed_rows(self):
        base = {
            "operation_id": new_op(),
            "request_digest": "0" * 64,
            "recorded_at": self.event.recorded_at,
            "correlation_id": new_op(),
            "actor_kind": "OPERATOR",
            "action": "AGENCY_RENAME",
            "outcome": "SUCCEEDED",
        }
        for changes in (
            {"actor_kind": "ROOT"},
            {"actor_kind": "SYSTEM_ADMIN"},  # without an id
            {"actor_id": ADMIN},  # an operator with an id
            {"request_digest": "Z" * 64},
            {"target_type": "system_admin"},  # a type without an id
            {"correlation_id": "0190A1B2-C3D4-7E5F-8A9B-0C1D2E3F4A5B"},
        ):
            with self.subTest(changes=changes), self.assertRaises(DatabaseError):
                with transaction.atomic(using=ROUTING_ALIAS):
                    RoutingAuditEvent(**{**base, **changes}).save(using=ROUTING_ALIAS)
        self.assertEqual(len(self.events()), 1)


class RoutingSchemaVerificationTests(RoutingAuditCase):
    def test_the_routing_database_passes(self):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            self.assertEqual(inspect_routing_audit_guards(cursor), set(ROUTING_APPEND_ONLY))

    def test_a_missing_trigger_or_an_unclassified_table_fails(self):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            try:
                cursor.execute("DROP TRIGGER cya_routing_audit_event_bu")
                with self.assertRaisesRegex(ValueError, "missing append-only triggers"):
                    inspect_routing_audit_guards(cursor)
            finally:
                cursor.execute("DROP TRIGGER IF EXISTS cya_routing_audit_event_bu")
                cursor.execute(append_only_triggers("routing_audit_event")[0])
            try:
                cursor.execute("CREATE TABLE unclassified_probe (id INTEGER PRIMARY KEY)")
                with self.assertRaisesRegex(ValueError, "unclassified routing tables"):
                    inspect_routing_audit_guards(cursor)
            finally:
                cursor.execute("DROP TABLE IF EXISTS unclassified_probe")
            inspect_routing_audit_guards(cursor)

    def test_verify_audit_schema_applies_the_routing_rules_to_the_routing_database(self):
        out = io.StringIO()
        with (
            override_settings(CYA_DATABASE_ROLE="schema_owner"),
            mock.patch(
                "cya.core.management.commands.verify_audit_schema.connection",
                connections[ROUTING_ALIAS],
            ),
        ):
            call_command("verify_audit_schema", stdout=out)
        self.assertIn("Verified the routing database: 18 append-only tables", out.getvalue())

    def test_verify_audit_schema_on_the_routing_database_fails_without_its_guards(self):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("DROP TRIGGER cya_routing_audit_event_bd")
        try:
            with (
                override_settings(CYA_DATABASE_ROLE="schema_owner"),
                mock.patch(
                    "cya.core.management.commands.verify_audit_schema.connection",
                    connections[ROUTING_ALIAS],
                ),
                self.assertRaisesRegex(CommandError, "Audit schema verification failed"),
            ):
                call_command("verify_audit_schema", stdout=io.StringIO())
        finally:
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute("DROP TRIGGER IF EXISTS cya_routing_audit_event_bd")
                cursor.execute(append_only_triggers("routing_audit_event")[1])
