"""The routing audit log and record_change (SPEC 9.0.0 TEN-9; issue #368, part A)."""

import io
import threading
import uuid
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connections, transaction
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from cya.core.audit_schema import inspect_routing_audit_guards
from cya.routing import audit
from cya.routing.audit import OperationConflict, RoutingActor, record_change, request_digest
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import AppendOnly, RoutingAuditEvent
from tools.audit_enforcement import append_only_triggers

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


class RoutingAuditCase(TransactionTestCase):
    databases = {"default", "routing"}

    def setUp(self):
        # The table refuses DELETE, so the flush that follows each test must find it empty.
        self.addCleanup(self.truncate)

    def truncate(self):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute("TRUNCATE TABLE routing_audit_event")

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

    def test_an_agency_event_is_refused_until_the_outbox_exists(self):
        with self.assertRaisesRegex(ValueError, "outbox"):
            self.record(new_op(), agency=ADMIN)
        self.assertEqual(self.events(), [])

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
        super().setUp()
        self.event = self.record(new_op()).event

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
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(DatabaseError) as caught:
                    with transaction.atomic(using=ROUTING_ALIAS):
                        with connections[ROUTING_ALIAS].cursor() as cursor:
                            cursor.execute(sql)
                self.assertEqual(caught.exception.args[0], 1644)
                self.assertIn("append-only table", str(caught.exception))
        self.assertEqual(RoutingAuditEvent.objects.get().outcome, "SUCCEEDED")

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
            self.assertEqual(inspect_routing_audit_guards(cursor), {"routing_audit_event"})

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
        self.assertIn("Verified the routing database: 1 append-only tables", out.getvalue())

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
