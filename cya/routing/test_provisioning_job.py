"""The provisioning job, its approval and its cleanup records (SPEC 15.3.0 TEN-10; issue #478).

The provisioning steps themselves are tested in test_provisioning (they need CREATE USER, so they
run only in the security lane). Here provision, and the checks and removals of the items a run
creates, are replaced, so the job's states, its recovery after a stop and its intent and outcome
records are tested without creating databases or accounts.
"""

import os
import shutil
import tempfile
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import DatabaseError, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.routing import names, provisioning, provisioning_job, provisioning_requests
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    ProvisioningApproval,
    ProvisioningJobChange,
    ProvisioningRequest,
    RoutingAuditEvent,
    SystemAdministrator,
)
from cya.routing.test_domains import make_admin
from cya.routing.tests import RoutingAuditCleanup

HOST = "localhost"


class Items:
    """Stand-ins for item_present and remove_item: a set of present items, and removals that fail."""

    def __init__(self, present=(), failing=()):
        self.present, self.failing, self.removed = set(present), set(failing), []

    def item_present(self, the_plan, host, item):
        return item in self.present

    def remove_item(self, the_plan, host, item):
        if item in self.failing:
            raise DatabaseError(1396, "not shown")
        self.present.discard(item)
        self.removed.append(item)

    def patch(self):
        return mock.patch.multiple(
            provisioning, item_present=self.item_present, remove_item=self.remove_item
        )


class JobCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        directory = tempfile.mkdtemp()
        os.chmod(directory, 0o700)
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        settings = override_settings(
            CYA_DATABASE_ROLE="schema_owner", CYA_AGENCY_CREDENTIALS_DIR=directory
        )
        settings.enable()
        self.addCleanup(settings.disable)
        sleep = mock.patch.object(provisioning.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    # How the job reaches each state from Queued.
    PATHS = {
        ProvisioningRequest.QUEUED: (),
        ProvisioningRequest.RUNNING: (ProvisioningRequest.RUNNING,),
        ProvisioningRequest.FAILED: (ProvisioningRequest.RUNNING, ProvisioningRequest.FAILED),
    }

    def request(self, state=ProvisioningRequest.QUEUED, *, approve=True):
        """A request submitted as the console submits one, moved to state as the job moves it.

        The triggers refuse a row or a change without its audit event (Codex, PR #499), so
        tests make requests the way the services do. It is approved by an operator, as the job
        needs (SPEC 15.3.0), unless approve is False.
        """
        row = provisioning_requests.submit(
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            name="Example Agency",
            time_zone="America/New_York",
            admin_email="admin@agency.example",
            synthetic=False,
            modules=("vehicle_checks",),
        )
        if approve:
            provisioning_job.approve(row.pk, label="Ops: test")
        old = ProvisioningRequest.QUEUED
        for new in self.PATHS[state]:
            host = HOST if new == ProvisioningRequest.RUNNING else None
            self.assertIsNotNone(provisioning_job.change_state(row.pk, old, new, runtime_host=host))
            old = new
        return ProvisioningRequest.objects.using(ROUTING_ALIAS).get(pk=row.pk)

    def state(self, row):
        row = ProvisioningRequest.objects.using(ROUTING_ALIAS).get(pk=row.pk)
        return row.state, row.reason

    def events(self, action):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action=action)
            .order_by("recorded_at", "id")
        )

    def outcomes(self):
        return [
            (event.new_snapshot["item"], event.new_snapshot["result"])
            for event in self.events(provisioning_job.OUTCOME_ACTION)
        ]

    def intents(self):
        return [event.new_snapshot["item"] for event in self.events(provisioning_job.INTENT_ACTION)]


class RequestRowTests(JobCase):
    """The request triggers (cya_routing 0002_database_rules, 0003): TEN-10's states, audited."""

    def update(self, row, sql, params=()):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                f"UPDATE routing_provisioning_request SET {sql} WHERE id = %s", [*params, row.pk]
            )

    def audited(
        self, row, action, sql, params=(), *, actor=None, outcome="SUCCEEDED", job_record=None
    ):
        """A bare UPDATE made with its own routing audit event, as the services make one.

        An operator's change also gets the job's record of it, as the job writes one, unless
        job_record is False (what the runtime login could do: it cannot write that record).
        """
        operation_id = new_id()
        actor = actor or RoutingActor.system_admin(str(self.admin.pk))
        if job_record is None:
            job_record = actor.kind == "OPERATOR"

        def apply():
            if job_record:
                ProvisioningJobChange.objects.using(ROUTING_ALIAS).create(
                    request_id=row.pk, operation_id=operation_id, recorded_at=timezone.now()
                )
            self.update(
                row,
                f"{sql}, change_operation_id = %s, state_changed_at = %s",
                [*params, operation_id, timezone.now()],
            )

        with transaction.atomic(using=ROUTING_ALIAS):
            record_change(
                operation_id=operation_id,
                actor=actor,
                action=action,
                target=("provisioning_request", row.pk),
                prior=None,
                new={"request_id": str(row.pk)},
                apply=apply,
                outcome=outcome,
            )

    def refused(self, call, *args, **kwargs):
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            call(*args, **kwargs)

    def test_only_tenten_transitions_are_allowed(self):
        row = self.request()
        self.audited(row, provisioning_requests.CANCEL_ACTION, "state = 'CANCELLED'")
        for state in ("QUEUED", "RUNNING", "DONE"):
            self.refused(
                self.audited, row, provisioning_requests.RETRY_ACTION, f"state = '{state}'"
            )
        self.assertEqual(self.state(row)[0], "CANCELLED")

    def test_any_active_administrator_may_cancel_or_retry_and_an_inactive_one_may_not(self):
        # Issue #506: SPEC TEN-10 lets any system administrator cancel or retry a request, not
        # only the one who submitted it; the event's administrator must be active.
        other = RoutingActor.system_admin(str(make_admin().pk))
        inactive = RoutingActor.system_admin(str(make_admin(active=False).pk))
        for state, action, sql in (
            (
                ProvisioningRequest.QUEUED,
                provisioning_requests.CANCEL_ACTION,
                "state = 'CANCELLED'",
            ),
            (ProvisioningRequest.FAILED, provisioning_requests.RETRY_ACTION, "state = 'QUEUED'"),
        ):
            with self.subTest(action=action):
                row = self.request(state)
                self.refused(self.audited, row, action, sql, actor=inactive)
                self.assertEqual(self.state(row)[0], state)
                self.audited(row, action, sql, actor=other)
                self.assertNotEqual(self.state(row)[0], state)

    def test_the_update_trigger_has_no_self_comparison(self):
        # Issue #506: migration 0003 removed "e.actor_id = e.actor_id", which was always true.
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                "SELECT ACTION_STATEMENT FROM information_schema.TRIGGERS "
                "WHERE TRIGGER_SCHEMA = DATABASE() AND TRIGGER_NAME = %s",
                ["cya_routing_provisioning_request_bu"],
            )
            (statement,) = cursor.fetchone()
        self.assertNotIn("e.actor_id = e.actor_id", statement)
        self.assertIn("e.actor_kind = 'SYSTEM_ADMIN' AND EXISTS", statement)

    def test_a_request_is_inserted_only_queued_with_its_submission_event(self):
        def insert(operation_id, **fields):
            now = timezone.now()
            values = dict(
                id=new_id(),
                operation_id=operation_id,
                change_operation_id=operation_id,
                agency_id=new_id(),
                name="Example Agency",
                time_zone="America/New_York",
                admin_email="admin@agency.example",
                synthetic=False,
                requested_by=self.admin,
                requested_at=now,
                state=ProvisioningRequest.QUEUED,
                state_changed_at=now,
            )
            values.update(fields)
            return ProvisioningRequest.objects.using(ROUTING_ALIAS).create(**values)

        # A bare INSERT, as the runtime login could make one, is refused: no event names it.
        self.refused(insert, new_id())
        # An event of another operation, action or administrator does not authorize it.
        submitted = self.request()
        self.refused(insert, submitted.operation_id)  # its event names another request
        other = make_admin()
        operation_id = new_id()
        row_id = new_id()
        with transaction.atomic(using=ROUTING_ALIAS):
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(str(other.pk)),
                action=provisioning_requests.SUBMIT_ACTION,
                target=("provisioning_request", row_id),
                prior=None,
                new={"request_id": row_id},
            )
        self.refused(insert, operation_id, id=row_id)  # requested_by is not the event's admin
        self.refused(insert, operation_id, id=row_id, requested_by=other, state="RUNNING")
        SystemAdministrator.objects.using(ROUTING_ALIAS).filter(pk=other.pk).update(
            active=False, deactivated_at=timezone.now()
        )
        self.refused(insert, operation_id, id=row_id, requested_by=other)  # no longer active
        self.assertEqual(ProvisioningRequest.objects.using(ROUTING_ALIAS).count(), 1)

    def test_a_change_without_its_own_event_is_refused(self):
        queued, failed, running = (
            self.request(),
            self.request(ProvisioningRequest.FAILED),
            self.request(ProvisioningRequest.RUNNING),
        )
        # Bare UPDATEs, as the runtime login could make them, with or without a new id.
        self.refused(self.update, queued, "state = 'CANCELLED'")
        self.refused(
            self.update, queued, "state = 'CANCELLED', change_operation_id = %s", [new_id()]
        )
        self.refused(self.update, failed, "state = 'QUEUED', change_operation_id = %s", [new_id()])
        self.refused(self.update, running, "state = 'DONE', change_operation_id = %s", [new_id()])
        # An event of the wrong action or actor kind does not authorize the change.
        self.refused(
            self.audited, queued, provisioning_requests.RETRY_ACTION, "state = 'CANCELLED'"
        )
        self.refused(
            self.audited,
            running,
            provisioning_job.FINISH_ACTION,
            "state = 'DONE'",
            outcome="DONE",
        )  # an administrator's event, not the job's
        self.refused(
            self.audited,
            running,
            provisioning_job.FINISH_ACTION,
            "state = 'DONE'",
            actor=RoutingActor.operator("Ops: test"),
            outcome="FAILED",
        )  # the outcome names another state
        # The job's events never authorize an administrator's cancel or retry (Codex, PR #499).
        operator = RoutingActor.operator("Ops: test")
        for row, state in ((queued, "CANCELLED"), (failed, "QUEUED")):
            for action in (provisioning_job.START_ACTION, provisioning_job.FINISH_ACTION):
                with self.subTest(state=state, action=action):
                    self.refused(
                        self.audited,
                        row,
                        action,
                        f"state = '{state}'",
                        actor=operator,
                        outcome=state,
                    )
        self.assertEqual(
            [self.state(row)[0] for row in (queued, failed, running)],
            ["QUEUED", "FAILED", "RUNNING"],
        )

    def test_a_job_transition_needs_the_jobs_own_record(self):
        # Codex, PR #499 review 6255396771: the runtime login can record an operator's FINISH
        # event and UPDATE the row, but cannot write the job's record of the change.
        running = self.request(ProvisioningRequest.RUNNING)
        queued = self.request()
        operator = RoutingActor.operator(provisioning_job.JOB_LABEL)
        for row, sql, action, outcome in (
            (running, "state = 'DONE'", provisioning_job.FINISH_ACTION, "DONE"),
            (running, "state = 'FAILED'", provisioning_job.FINISH_ACTION, "FAILED"),
            (
                queued,
                "state = 'RUNNING', runtime_host = 'localhost'",
                provisioning_job.START_ACTION,
                "RUNNING",
            ),
        ):
            with self.subTest(outcome=outcome):
                self.refused(
                    self.audited,
                    row,
                    action,
                    sql,
                    actor=operator,
                    outcome=outcome,
                    job_record=False,
                )
        # The record needs its operator event, and is append-only.
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            ProvisioningJobChange.objects.using(ROUTING_ALIAS).create(
                request_id=running.pk, operation_id=new_id(), recorded_at=timezone.now()
            )
        for sql in (
            "UPDATE routing_provisioning_job_change SET recorded_at = UTC_TIMESTAMP()",
            "DELETE FROM routing_provisioning_job_change",
        ):
            with self.subTest(sql=sql.split()[0]), self.assertRaises(DatabaseError):
                with transaction.atomic(using=ROUTING_ALIAS):
                    with connections[ROUTING_ALIAS].cursor() as cursor:
                        cursor.execute(sql)
        self.assertEqual([self.state(row)[0] for row in (running, queued)], ["RUNNING", "QUEUED"])
        # The job's own changes carry their record.
        provisioning_job.change_state(running.pk, "RUNNING", "DONE")
        changes = ProvisioningJobChange.objects.using(ROUTING_ALIAS).filter(request_id=running.pk)
        self.assertEqual(changes.count(), 2)  # its start and its outcome

    def test_an_event_authorizes_one_change(self):
        row = self.request(ProvisioningRequest.FAILED)
        self.audited(row, provisioning_requests.RETRY_ACTION, "state = 'QUEUED'")
        # The retry's event is the row's change id now; replaying it after a later change fails.
        retry = ProvisioningRequest.objects.using(ROUTING_ALIAS).get(pk=row.pk).change_operation_id
        provisioning_job.change_state(row.pk, "QUEUED", "RUNNING", runtime_host=HOST)
        provisioning_job.change_state(row.pk, "RUNNING", "FAILED")
        self.refused(self.update, row, "state = 'QUEUED', change_operation_id = %s", [retry])
        self.assertEqual(self.state(row)[0], "FAILED")

    def test_a_request_is_fixed_once_made_and_never_deleted(self):
        row = self.request()
        for sql in ("name = 'Other'", "agency_id = %s", "admin_email = 'x@y.example'"):
            params = [new_id()] if "%s" in sql else []
            with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
                self.update(row, f"state = 'CANCELLED', {sql}", params)
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            with connections[ROUTING_ALIAS].cursor() as cursor:
                cursor.execute("DELETE FROM routing_provisioning_request WHERE id = %s", [row.pk])
        self.assertEqual(self.state(row)[0], "QUEUED")

    def test_the_runtime_host_is_set_only_when_a_run_starts(self):
        row = self.request(ProvisioningRequest.FAILED)
        self.refused(
            self.audited,
            row,
            provisioning_requests.RETRY_ACTION,
            "state = 'QUEUED', runtime_host = 'elsewhere'",
        )
        self.audited(row, provisioning_requests.RETRY_ACTION, "state = 'QUEUED'")
        self.audited(
            row,
            provisioning_job.START_ACTION,
            "state = 'RUNNING', runtime_host = 'elsewhere'",
            actor=RoutingActor.operator("Ops: test"),
            outcome="RUNNING",
        )
        self.assertEqual(self.state(row)[0], "RUNNING")


class ApprovalTests(JobCase):
    """SPEC 15.3.0: the job runs only a request an operator approved on the server."""

    def run_job(self):
        def provision(request, *, agency_id, stdout, recorder):
            pass

        with mock.patch.object(provisioning, "provision", provision), Items().patch():
            return provisioning_job.run(runtime_host=HOST, service_user="cya")

    def test_the_job_runs_only_an_approved_request(self):
        waiting, approved = self.request(approve=False), self.request()
        self.assertEqual(self.run_job().counts, {"DONE": 1})
        self.assertEqual(self.state(approved)[0], "DONE")
        self.assertEqual(self.state(waiting)[0], "QUEUED")
        self.assertEqual(provisioning_job.pending_approval(), [waiting])
        provisioning_job.approve(waiting.pk, label="Ops: checked the request")
        self.assertEqual(provisioning_job.pending_approval(), [])
        self.assertEqual(self.run_job().counts, {"DONE": 1})
        self.assertEqual(self.state(waiting)[0], "DONE")

    def test_forged_evidence_cannot_start_an_unapproved_request(self):
        # Codex, PR #499: the runtime login can record a SUBMIT event and the request itself
        # (as the console does) and then an operator's START event. Without an approval, which
        # it cannot write, the request still never runs.
        row = self.request(approve=False)
        rows = RequestRowTests(methodName="run")
        rows.admin = self.admin
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            rows.audited(
                row,
                provisioning_job.START_ACTION,
                "state = 'RUNNING', runtime_host = 'localhost'",
                actor=RoutingActor.operator(provisioning_job.JOB_LABEL),
                outcome="RUNNING",
            )
        with self.assertRaises(DatabaseError):
            provisioning_job.change_state(row.pk, "QUEUED", "RUNNING", runtime_host=HOST)
        self.assertEqual(self.state(row)[0], "QUEUED")

    def test_an_approval_needs_a_queued_request_and_its_own_event(self):
        def insert(request, operation_id=None):
            ProvisioningApproval.objects.using(ROUTING_ALIAS).create(
                request=request, operation_id=operation_id or new_id(), approved_at=timezone.now()
            )

        queued = self.request(approve=False)
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            insert(queued)  # no event names it
        # An administrator's event, or an operator's event of another action, is not enough.
        for actor, action in (
            (RoutingActor.system_admin(str(self.admin.pk)), provisioning_job.APPROVE_ACTION),
            (RoutingActor.operator("Ops: test"), provisioning_job.START_ACTION),
        ):
            with self.subTest(action=action, actor=actor.kind):
                operation_id = new_id()
                with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
                    record_change(
                        operation_id=operation_id,
                        actor=actor,
                        action=action,
                        target=("provisioning_request", queued.pk),
                        prior=None,
                        new={"approved": True},
                    )
                    insert(queued, operation_id)
        provisioning_requests.cancel(
            str(queued.pk), actor_id=str(self.admin.pk), operation_id=new_id()
        )
        with self.assertRaises(provisioning_job.ApprovalRefused):
            provisioning_job.approve(queued.pk, label="Ops: test")  # cancelled
        self.assertFalse(ProvisioningApproval.objects.using(ROUTING_ALIAS).exists())

    def test_an_approval_is_audited_once_and_append_only(self):
        row = self.request(approve=False)
        approval = provisioning_job.approve(row.pk, label="Ops: checked the request")
        (event,) = self.events(provisioning_job.APPROVE_ACTION)
        self.assertEqual(
            (event.actor_kind, event.actor_label, event.operation_id, event.target_id),
            ("OPERATOR", "Ops: checked the request", approval.operation_id, str(row.pk)),
        )
        self.assertIsNone(event.agency_id)
        self.assertNotIn("admin@agency.example", str(event.new_snapshot))
        for request_id, message in (
            (row.pk, "already approved"),
            (new_id(), "no such"),
            ("not-an-id", "not a provisioning request id"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(provisioning_job.ApprovalRefused, message):
                    provisioning_job.approve(request_id, label="Ops: test")
        for sql in (
            "UPDATE routing_provisioning_approval SET approved_at = UTC_TIMESTAMP()",
            "DELETE FROM routing_provisioning_approval",
        ):
            with self.subTest(sql=sql.split()[0]):
                with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
                    with connections[ROUTING_ALIAS].cursor() as cursor:
                        cursor.execute(sql)
        self.assertEqual(len(self.events(provisioning_job.APPROVE_ACTION)), 1)

    def test_a_retried_request_keeps_its_approval(self):
        row = self.request(ProvisioningRequest.FAILED)
        provisioning_requests.retry(str(row.pk), actor_id=str(self.admin.pk), operation_id=new_id())
        self.assertEqual(self.run_job().counts, {"DONE": 1})
        self.assertEqual(self.state(row)[0], "DONE")

    def test_the_operator_command_lists_shows_and_approves(self):
        row = self.request(approve=False)

        def command(*args):
            out = StringIO()
            call_command("approve_provisioning_request", *args, stdout=out)
            return out.getvalue()

        listed = command("--list")
        self.assertIn(str(row.pk), listed)
        self.assertIn("Example Agency (production agency, America/New_York)", listed)
        self.assertIn(str(row.pk), command("--request", str(row.pk), "--show"))
        self.assertFalse(ProvisioningApproval.objects.using(ROUTING_ALIAS).exists())
        for args in (
            (),
            ("--request", str(row.pk)),
            ("--request", str(row.pk), "--operator", " "),
            ("--list", "--request", str(row.pk)),
            ("--request", str(row.pk), "--show", "--operator", "Ops: test"),
            ("--request", "not-an-id", "--operator", "Ops: test"),
        ):
            with self.subTest(args=args), self.assertRaises(CommandError):
                command(*args)
        self.assertIn(
            "Approved", command("--request", str(row.pk), "--operator", "Ops: checked it")
        )
        self.assertEqual(command("--list").strip(), "No request is awaiting approval.")
        with self.assertRaisesRegex(CommandError, "already approved"):
            command("--request", str(row.pk), "--operator", "Ops: again")


class RunTests(JobCase):
    def run_job(self, provision):
        with mock.patch.object(provisioning, "provision", provision), Items().patch():
            return provisioning_job.run(runtime_host=HOST, service_user="cya")

    def test_a_queued_request_runs_to_done_with_its_agency_id(self):
        row = self.request()
        seen = {}

        def provision(request, *, agency_id, stdout, recorder):
            seen.update(request=request, agency_id=agency_id)

        result = self.run_job(provision)
        self.assertEqual(self.state(row), ("DONE", ""))
        self.assertEqual(seen["agency_id"], row.agency_id)
        self.assertEqual(seen["request"].runtime_host, HOST)
        self.assertEqual(seen["request"].service_user, "cya")
        self.assertEqual(result.counts, {"DONE": 1})
        self.assertEqual(result.alerts, [])
        start, finish = (
            self.events(provisioning_job.START_ACTION)[0],
            self.events(provisioning_job.FINISH_ACTION)[0],
        )
        self.assertEqual((start.outcome, finish.outcome), ("RUNNING", "DONE"))
        self.assertEqual(start.actor_label, provisioning_job.JOB_LABEL)
        self.assertIsNone(start.agency_id)
        self.assertNotIn("admin@agency.example", str(start.new_snapshot))
        refreshed = ProvisioningRequest.objects.using(ROUTING_ALIAS).get(pk=row.pk)
        self.assertEqual(refreshed.runtime_host, HOST)

    def test_outcomes_refused_busy_failed_and_needs_operator(self):
        cause = DatabaseError(1045, "access denied for 'secret'")
        cases = [
            (provisioning.ProvisioningRefused("the launch gate is closed"), "REFUSED"),
            (provisioning.ProvisioningBusy("another provisioning is running"), "FAILED"),
            (provisioning.ProvisioningFailed("grants", cause, []), "FAILED"),
            (provisioning.ProvisioningFailed("grants", cause, ["database"]), "NEEDS_OPERATOR"),
        ]
        for error, expected in cases:
            with self.subTest(expected=expected, error=type(error).__name__):
                row = self.request()

                def provision(request, *, agency_id, stdout, recorder, error=error):
                    raise error

                result = self.run_job(provision)
                state, reason = self.state(row)
                self.assertEqual(state, expected)
                self.assertNotIn("secret", reason)
                self.assertEqual(bool(result.alerts), expected == "NEEDS_OPERATOR")
        self.assertEqual(self.state(row)[1], "cleanup could not remove: database")

    def test_a_request_cancelled_before_it_starts_is_not_run(self):
        row = self.request()
        provisioning_requests.cancel(
            str(row.pk), actor_id=str(self.admin.pk), operation_id=new_id()
        )
        with mock.patch.object(provisioning, "provision") as provision:
            self.assertIsNone(provisioning_job.run_one(row, runtime_host=HOST))
        provision.assert_not_called()
        self.assertEqual(self.state(row)[0], "CANCELLED")

    def test_a_second_pass_waits_for_the_first(self):
        with provisioning_job._JobLock():
            other = connections.create_connection(ROUTING_ALIAS)
            try:
                with mock.patch.object(provisioning, "_routing_cursor", other.cursor):
                    with self.assertRaises(provisioning_job.JobBusy):
                        provisioning_job.run(runtime_host=HOST)
            finally:
                other.close()

    def test_the_command_alerts_when_a_request_needs_an_operator(self):
        self.request()

        def provision(request, *, agency_id, stdout, recorder):
            raise provisioning.ProvisioningFailed("grants", OSError(), ["runtime account"])

        out, err = StringIO(), StringIO()
        with mock.patch.object(provisioning, "provision", provision), Items().patch():
            with self.assertRaises(CommandError):
                call_command("run_provisioning", runtime_host=HOST, stdout=out, stderr=err)
        self.assertIn("needs_operator=1", out.getvalue())
        self.assertIn("needs an operator", err.getvalue())


class CleanupRecordTests(JobCase):
    """Each removal is an intent, then an outcome, each committed before the next action."""

    def undo(self, row, items, steps):
        recorder = provisioning_job.CleanupRecorder(
            row, provisioning.cleanup_plan(row.agency_id), HOST
        )
        undo = provisioning._Undo(recorder=recorder)
        for label in steps:
            undo.push(label, lambda label=label: provisioning.remove_item(None, HOST, label))
        with items.patch():
            return undo.run()

    def test_a_failed_runs_cleanup_records_intent_and_outcome_for_each_present_item(self):
        row = self.request(ProvisioningRequest.RUNNING)
        items = Items(present={"database", "credentials file"}, failing={"database"})
        leftovers = self.undo(row, items, ["database", "runtime account", "credentials file"])
        self.assertEqual(leftovers, ["database"])
        # The runtime account was never created: no intent, no outcome.
        self.assertEqual(self.intents(), ["credentials file", "database"])
        self.assertEqual(
            self.outcomes(), [("credentials file", "REMOVED"), ("database", "NOT_REMOVED")]
        )
        intent = self.events(provisioning_job.INTENT_ACTION)[0]
        outcome = self.events(provisioning_job.OUTCOME_ACTION)[0]
        self.assertEqual(outcome.target_id, intent.pk)
        self.assertEqual(intent.target_id, row.pk)

    def test_nothing_is_removed_when_its_intent_cannot_be_recorded(self):
        row = self.request(ProvisioningRequest.RUNNING)
        items = Items(present={"database"})
        with mock.patch.object(
            provisioning_job, "record_change", side_effect=DatabaseError(2006, "gone")
        ):
            leftovers = self.undo(row, items, ["database"])
        self.assertEqual(leftovers, ["database"])
        self.assertEqual(items.removed, [])

    def test_the_next_start_completes_an_intent_left_without_an_outcome(self):
        row = self.request(ProvisioningRequest.RUNNING)
        recorder = provisioning_job.CleanupRecorder(
            row, provisioning.cleanup_plan(row.agency_id), HOST
        )
        items = Items(present={"database", "runtime account"})
        with items.patch():
            recorder.record_intent("database")
            recorder.record_intent("runtime account")
            items.present.discard("database")  # Removed, then the job stopped.
            self.assertEqual(provisioning_job.finish_open_intents(), 0)
        self.assertEqual(
            sorted(self.outcomes()),
            [("database", "REMOVED_AFTER_STOP"), ("runtime account", "REMOVED")],
        )
        self.assertEqual(provisioning_job.open_intents(), [])


class RecoveryTests(JobCase):
    """A request the job left Running when it stopped."""

    def test_done_when_its_routing_entry_exists(self):
        row = self.request(ProvisioningRequest.RUNNING)
        Agency.objects.using(ROUTING_ALIAS).create(
            id=row.agency_id, name=row.name, database_name=names.database_name(row.agency_id)
        )
        with Items().patch():
            provisioning_job.reconcile(row)
        self.assertEqual(self.state(row)[0], "DONE")
        self.assertEqual(self.intents(), [])

    def test_failed_once_its_leftovers_are_removed(self):
        row = self.request(ProvisioningRequest.RUNNING)
        items = Items(present={"database", "runtime account"})
        with items.patch():
            provisioning_job.reconcile(row)
        self.assertEqual(self.state(row), ("FAILED", provisioning_job.INTERRUPTED))
        self.assertEqual(items.removed, ["runtime account", "database"])
        self.assertEqual(self.outcomes(), [("runtime account", "REMOVED"), ("database", "REMOVED")])

    def test_needs_operator_when_a_removal_fails_then_the_operator_cleans_up(self):
        row = self.request(ProvisioningRequest.RUNNING)
        items = Items(present={"database"}, failing={"database"})
        with items.patch():
            result = provisioning_job.run(runtime_host=HOST)
        self.assertEqual(self.state(row), ("NEEDS_OPERATOR", "cleanup could not remove: database"))
        self.assertEqual(len(result.alerts), 1)

        with self.assertRaises(provisioning_job.CleanupRefused):
            provisioning_job.operator_cleanup(self.request().pk, label="Ops: test")
        items.failing.clear()
        with items.patch():
            remaining = provisioning_job.operator_cleanup(row.pk, label="Ops: disk fixed")
        self.assertEqual(remaining, [])
        self.assertEqual(self.state(row), ("FAILED", provisioning_job.OPERATOR_CLEANED))
        last = self.events(provisioning_job.FINISH_ACTION)[-1]
        self.assertEqual(last.actor_label, "Ops: disk fixed")
        self.assertEqual(self.outcomes()[-1], ("database", "REMOVED"))
