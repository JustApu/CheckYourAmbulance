"""Provisioning requests in the console (SPEC 15.0.0 TEN-10; issue #478, part B)."""

from unittest import mock

from django.test import RequestFactory, TransactionTestCase

from cya.accounts.fields import new_id
from cya.routing import launch_gate, provisioning_job, provisioning_requests, provisioning_views
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import ProvisioningApproval, ProvisioningRequest, RoutingAuditEvent
from cya.routing.test_domains import make_admin, make_agency
from cya.routing.tests import RoutingAuditCleanup

FIELDS = {
    "name": "Example Agency",
    "time_zone": "America/Chicago",
    "admin_email": "first.admin@agency.example",
    "synthetic": False,
    "modules": ("vehicle_checks",),
}


def set_state(row, *states):
    """Move a request as the job does: each change with its audit event (the triggers need it).

    A request the job starts is approved by an operator first (SPEC 15.3.0).
    """
    old = ProvisioningRequest.objects.using(ROUTING_ALIAS).get(pk=row.pk).state
    approvals = ProvisioningApproval.objects.using(ROUTING_ALIAS).filter(request_id=row.pk)
    if ProvisioningRequest.RUNNING in states and not approvals.exists():
        provisioning_job.approve(row.pk, label="Ops: test")
    for state in states:
        host = "localhost" if state == ProvisioningRequest.RUNNING else None
        assert provisioning_job.change_state(row.pk, old, state, runtime_host=host) is not None
        old = state


class RequestCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()

    def submit(self, operation_id=None, actor=None, **fields):
        return provisioning_requests.submit(
            actor_id=str((actor or self.admin).pk),
            operation_id=operation_id or new_id(),
            **{**FIELDS, **fields},
        )

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(provisioning_requests.RequestRefused) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.args[0], code)

    def events(self, action):
        return list(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action=action)
            .order_by("recorded_at", "id")
        )

    def rows(self):
        return list(ProvisioningRequest.objects.using(ROUTING_ALIAS).all())


class SubmitTests(RequestCase):
    def test_inventory_only_agency_can_be_queued(self):
        row = self.submit(modules=("inventory",))
        self.assertEqual(row.modules, ("inventory",))
        self.assertEqual(row.state, ProvisioningRequest.QUEUED)

    def test_an_accepted_request_is_queued_with_a_fixed_agency_id_and_audited(self):
        operation_id = new_id()
        row = self.submit(operation_id)
        self.assertEqual(row.state, ProvisioningRequest.QUEUED)
        self.assertEqual(row.operation_id, operation_id)
        self.assertNotEqual(row.agency_id, row.pk)
        (event,) = self.events(provisioning_requests.SUBMIT_ACTION)
        self.assertEqual((event.target_id, event.outcome), (row.pk, "SUCCEEDED"))
        self.assertEqual(event.actor_id, self.admin.pk)
        self.assertIsNone(event.agency_id)
        self.assertNotIn(FIELDS["admin_email"], str(event.new_snapshot))
        # The same form again records nothing new and returns the same request.
        again = self.submit(operation_id)
        self.assertEqual(again.pk, row.pk)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(self.events(provisioning_requests.SUBMIT_ACTION)), 1)

    def test_a_request_that_fails_a_check_is_refused_recorded_and_not_queued(self):
        cases = [
            ("invalid_name", {"name": "  "}),
            ("invalid_synthetic_name", {"synthetic": True}),
            ("invalid_synthetic_name", {"name": "Synthetic test agency 2"}),
            ("invalid_time_zone", {"time_zone": "Central Time"}),
            ("invalid_admin_email", {"admin_email": "not-an-address"}),
            # SPEC 16.0.0 TEN-7: at least one module, no default.
            ("no_modules", {"modules": ()}),
            ("invalid_modules", {"modules": ("parking",)}),
        ]
        for code, fields in cases:
            with self.subTest(code=code, fields=fields):
                self.refused(code, self.submit, **fields)
        self.assertEqual(self.rows(), [])
        events = self.events(provisioning_requests.SUBMIT_ACTION)
        self.assertEqual(len(events), len(cases))
        self.assertEqual(
            [event.reason_code for event in events], [code.upper() for code, _ in cases]
        )
        self.assertTrue(all(event.outcome == "REFUSED" for event in events))

    def test_the_launch_gate_is_checked_as_the_dry_run_checks_it(self):
        make_agency()  # A production agency exists.
        with mock.patch.object(launch_gate, "MULTI_AGENCY_GATE_PASSED", False):
            self.refused("launch_gate_closed", self.submit)
            synthetic = self.submit(name="Synthetic test agency B", synthetic=True)
        self.assertEqual(synthetic.state, ProvisioningRequest.QUEUED)
        # The gate passed on 2026-12-10 (#372), so a second production agency is accepted.
        second = self.submit(name="Second Agency")
        self.assertEqual(second.state, ProvisioningRequest.QUEUED)

    def test_only_an_active_administrator_without_troubleshooting_access(self):
        self.refused("system_admin_actor_inactive", self.submit, actor=make_admin(active=False))
        with mock.patch.object(
            provisioning_requests.troubleshoot, "current_access", return_value=object()
        ):
            self.refused("troubleshooting_access_open", self.submit)
        self.assertEqual(self.rows(), [])
        self.refused("invalid_operation", self.submit, operation_id="not-a-uuid")


class CancelRetryTests(RequestCase):
    def change(self, service, row, operation_id=None):
        return service(
            str(row.pk), actor_id=str(self.admin.pk), operation_id=operation_id or new_id()
        )

    def set_state(self, row, *states):
        set_state(row, *states)

    def test_a_queued_request_can_be_cancelled_once_and_never_after_it_starts(self):
        row = self.submit()
        operation_id = new_id()
        cancelled = self.change(provisioning_requests.cancel, row, operation_id)
        self.assertEqual(cancelled.state, ProvisioningRequest.CANCELLED)
        # A repeat of the same form is answered from the first result.
        self.change(provisioning_requests.cancel, row, operation_id)
        self.assertEqual(len(self.events(provisioning_requests.CANCEL_ACTION)), 1)
        self.refused("request_not_queued", self.change, provisioning_requests.cancel, row)

        started = self.submit()
        self.set_state(started, "RUNNING")
        self.refused("request_not_queued", self.change, provisioning_requests.cancel, started)

    def test_only_a_failed_request_is_retried_and_it_keeps_its_agency_id(self):
        row = self.submit()
        self.refused("request_not_failed", self.change, provisioning_requests.retry, row)
        self.set_state(row, "RUNNING", "FAILED")
        retried = self.change(provisioning_requests.retry, row)
        self.assertEqual((retried.state, retried.reason), (ProvisioningRequest.QUEUED, ""))
        self.assertEqual(retried.agency_id, row.agency_id)

        refused = self.submit()
        self.set_state(refused, "RUNNING", "REFUSED")
        self.refused("request_not_failed", self.change, provisioning_requests.retry, refused)
        operator = self.submit()
        self.set_state(operator, "RUNNING", "NEEDS_OPERATOR")
        self.refused("request_not_failed", self.change, provisioning_requests.retry, operator)

    def test_an_operation_id_names_one_change(self):
        row = self.submit()
        operation_id = new_id()
        self.change(provisioning_requests.cancel, row, operation_id)
        self.refused(
            "operation_id_conflict", self.change, provisioning_requests.retry, row, operation_id
        )


class ConsoleViewTests(RequestCase):
    def request(self, path, data=None):
        factory = RequestFactory()
        request = factory.get(path) if data is None else factory.post(path, data)
        request.cya_system_admin = self.admin
        request._dont_enforce_csrf_checks = True
        return request

    def test_the_page_lists_requests_with_their_actions(self):
        queued = self.submit()
        done = self.submit(name="Synthetic test agency D", synthetic=True)
        set_state(done, "RUNNING", "DONE")
        response = provisioning_views.home(self.request(provisioning_views.PAGE))
        body = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body.count("<h1"), 1)
        self.assertIn(f"/system-admin/agencies/requests/{queued.pk}/cancel/", body)
        self.assertIn(f"/system-admin/agencies/{done.agency_id}/", body)
        self.assertNotIn(FIELDS["admin_email"], body)

    def test_a_queued_request_shows_whether_an_operator_approved_it(self):
        waiting = self.submit()
        approved = self.submit(name="Synthetic test agency A", synthetic=True)
        provisioning_job.approve(approved.pk, label="Ops: test")
        rows = {row.pk: row for row in provisioning_requests.recent()}
        self.assertEqual((rows[waiting.pk].approved, rows[approved.pk].approved), (False, True))
        body = provisioning_views.home(self.request(provisioning_views.PAGE)).content.decode()
        self.assertEqual(body.count("Awaiting an operator's approval"), 1)
        self.assertEqual(body.count('<br><span class="muted">Approved</span>'), 1)

    def test_submitting_queues_and_a_refusal_keeps_the_form(self):
        data = {**FIELDS, "operation_id": new_id()}
        del data["synthetic"]
        response = provisioning_views.submit(self.request("/x/", data))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"{provisioning_views.PAGE}?saved=submitted")
        self.assertEqual(len(self.rows()), 1)

        bad = {**data, "operation_id": new_id(), "time_zone": "Mars/Olympus"}
        response = provisioning_views.submit(self.request("/x/", bad))
        body = response.content.decode()
        self.assertEqual(response.status_code, 400)
        self.assertIn(provisioning_views.ERRORS["invalid_time_zone"], body)
        self.assertIn('value="Example Agency"', body)
        self.assertEqual(len(self.rows()), 1)

    def test_the_page_is_refused_during_troubleshooting_access(self):
        with mock.patch.object(
            provisioning_views.troubleshoot, "current_access", return_value=object()
        ):
            response = provisioning_views.home(self.request(provisioning_views.PAGE))
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("Request agency", response.content.decode())
