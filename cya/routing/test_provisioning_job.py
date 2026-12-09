"""The provisioning job and its cleanup records (SPEC 15.0.0 TEN-10; issue #478, part A).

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
from cya.routing import names, provisioning, provisioning_job
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import Agency, ProvisioningRequest, RoutingAuditEvent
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

    def request(self, state=ProvisioningRequest.QUEUED, **fields):
        now = timezone.now()
        values = dict(
            operation_id=new_id(),
            agency_id=new_id(),
            name="Example Agency",
            time_zone="America/New_York",
            admin_email="admin@agency.example",
            synthetic=False,
            requested_by=self.admin,
            requested_at=now,
            state=state,
            state_changed_at=now,
            runtime_host=HOST if state != ProvisioningRequest.QUEUED else "",
        )
        values.update(fields)
        return ProvisioningRequest.objects.using(ROUTING_ALIAS).create(**values)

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
    """The trigger of migration cya_routing 0019 (TEN-10's states)."""

    def update(self, row, sql, params=()):
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                f"UPDATE routing_provisioning_request SET {sql} WHERE id = %s", [*params, row.pk]
            )

    def test_only_tenten_transitions_are_allowed(self):
        row = self.request()
        self.update(row, "state = 'CANCELLED'")
        for state in ("QUEUED", "RUNNING", "DONE"):
            with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
                self.update(row, "state = %s", [state])
        self.assertEqual(self.state(row)[0], "CANCELLED")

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
        with self.assertRaises(DatabaseError), transaction.atomic(using=ROUTING_ALIAS):
            self.update(row, "state = 'QUEUED', runtime_host = 'elsewhere'")
        self.update(row, "state = 'QUEUED'")
        self.update(row, "state = 'RUNNING', runtime_host = 'elsewhere'")
        self.assertEqual(self.state(row)[0], "RUNNING")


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
        ProvisioningRequest.objects.using(ROUTING_ALIAS).filter(pk=row.pk).update(
            state="CANCELLED", state_changed_at=timezone.now()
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
