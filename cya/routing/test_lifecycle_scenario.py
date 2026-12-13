"""One agency taken through its lifecycle in sequence (issue #500).

The single steps have their own tests: test_offboarding (start, cancel), test_offboarding_jobs (the
warnings and the drop), cya/view_as/test_offboarding (read-only access), test_commands (the fence
and its drain) and test_provisioning_job (the provisioning job and its retry). Here one agency
runs through them in order, with a real agency database, and each step is checked through the
same middleware stack a request takes, so a state one step leaves behind is the state the next
step meets. The rules being checked are summarized, with their SPEC sections, in
docs/routing-concurrency.md.

Nothing here races two threads: where a change must happen between a request's selection and its
lease, it is made at that point by wrapping request_lease, as cya/view_as/test_offboarding does.
"""

import os
from contextlib import contextmanager
from datetime import timedelta
from io import StringIO
from unittest import mock, skipUnless

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.management import CommandError, call_command
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections
from django.http import HttpResponse
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.middleware import SESSION_USER_KEY
from cya.accounts.models import Organization
from cya.accounts.views import sign_out
from cya.routing import (
    middleware,
    offboarding,
    provisioning,
    provisioning_job,
    provisioning_requests,
    schema,
)
from cya.routing.context import ROUTING_ALIAS, physical_name
from cya.routing.management.commands import for_agencies
from cya.routing.management.commands.for_agencies import selected_agencies
from cya.routing.middleware import SESSION_AGENCY_KEY, SIGN_OUT_PATH, AgencyMiddleware
from cya.routing.models import (
    Agency,
    AgencyOffboardingEnd,
    ProvisioningRequest,
    RoutingAuditEvent,
)
from cya.routing.test_domains import make_admin, make_agency
from cya.routing.test_offboarding_jobs import DAY, JOB_SETTINGS, REASON, JobEnvironment
from cya.routing.tests import RoutingAuditCleanup
from cya.view_as.offboarding import (
    ENDED_TEXT,
    OffboardingAuditMiddleware,
    OffboardingMiddleware,
)

UPGRADING = "Agency being upgraded. Try again shortly."


def _organizations(request):
    """A read of the agency's own data, and a write when the request is a POST."""
    if request.method == "POST":
        Organization.objects.create(name="Written by the scenario", station_zone="UTC")
    return HttpResponse(str(Organization.objects.count()))


class AgencyRequests:
    """Mixin: requests of one agency through AgencyMiddleware and the offboarding middlewares,
    in their settings.MIDDLEWARE order, around a stub view (the user is set, as
    CurrentUserMiddleware would set it)."""

    def send(self, method="get", path="/scenario/", *, user=None, view=_organizations, **options):
        session = options.get("session")
        request = getattr(RequestFactory(), method)(path)
        request.session = session if session is not None else self.session()
        request.cya_user = user

        def inner(request):
            return OffboardingMiddleware(view)(request)

        return OffboardingAuditMiddleware(AgencyMiddleware(inner))(request)

    def session(self):
        session = SessionStore()
        session[SESSION_AGENCY_KEY] = str(self.agency.pk)
        return session

    def assert_served(self, response, body=None):
        self.assertEqual(response.status_code, 200, response.content)
        if body is not None:
            self.assertEqual(response.content.decode(), body)


@JOB_SETTINGS
class LifecycleScenarioTests(
    AgencyRequests, JobEnvironment, RoutingAuditCleanup, TransactionTestCase
):
    """An agency with its own database, cloned from the test agency's migrated schema."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()
        connections[DEFAULT_DB_ALIAS].creation.clone_test_db(
            suffix=self.agency.database_name, verbosity=0, keepdb=False
        )
        self.physical = physical_name(self.agency.database_name)
        self.addCleanup(self.drop_physical, self.physical)
        # The routing row's record, as provisioning writes it (issue #392): read from the
        # agency's own database as the schema owner.
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(
            applied_migrations=schema._read_record(str(self.agency.pk))
        )
        schema.forget()
        self.addCleanup(schema.forget)
        self.set_up_job_environment()
        administrator = mock.patch(
            "cya.view_as.offboarding.is_administrator",
            side_effect=lambda user: user is self.administrator,
        )
        administrator.start()
        self.addCleanup(administrator.stop)
        # The stub route stands for a route marked readable while offboarding (cya.view_as.routes).
        readable = mock.patch(
            "cya.view_as.offboarding.route_is_readable_while_offboarding", return_value=True
        )
        readable.start()
        self.addCleanup(readable.stop)
        self.administrator = self.user("chief@agency.example.test")
        self.crew = self.user("crew@agency.example.test")

    def user(self, email):
        """A signed-in user as CurrentUserMiddleware sets one: what the views read of it."""
        user_id = new_id()
        return mock.Mock(
            pk=user_id,
            id=user_id,
            email=email,
            display_name="",
            organization_id=str(self.agency.pk),
        )

    def start(self, now=None):
        self.row = offboarding.start_offboarding(
            str(self.agency.pk),
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            reason=REASON,
            now=now,
        )
        self.due = self.row.drop_due_at
        return self.row

    def cancel(self):
        return offboarding.cancel_offboarding(
            str(self.agency.pk), actor_id=str(self.admin.pk), operation_id=new_id(), reason=REASON
        )

    def migrate(self):
        """for_agencies -- migrate as migrate_agencies runs it (offboarding agencies included), with
        its drain wait recorded instead of slept."""
        out = StringIO()
        agency_id = str(self.agency.pk)
        with mock.patch.object(for_agencies.time, "sleep") as sleep:
            call_command(
                "for_agencies",
                "--agency",
                agency_id,
                "--include-suspended",
                "--",
                "migrate",
                stdout=out,
            )
        sleep.assert_called_with(schema.drain_seconds())
        return out.getvalue()

    def assert_read_only(self):
        """The offboarding rules (TEN-14): the Administrator reads; a write, a non-Administrator
        and every other method are refused; signing out is admitted, on a read-only connection."""
        self.assert_served(self.send(user=self.administrator))
        refused = self.send("post", user=self.administrator)
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(self.events("OFFBOARDING_DENIED")[-1].reason_code, "METHOD_NOT_READ_ONLY")
        crew_session = self.session()
        ended = self.send(user=self.crew, session=crew_session)
        self.assertEqual((ended.status_code, ended.content.decode()), (403, ENDED_TEXT))
        self.assertNotIn(SESSION_AGENCY_KEY, crew_session)
        # Sign-out reaches its view unframed, but its agency connection is read-only too: a
        # write there fails (1792) ...
        with self.assertRaises(DatabaseError) as caught:
            self.send("post", SIGN_OUT_PATH, user=self.administrator)
        self.assertEqual(caught.exception.args[0], 1792)
        # ... and the real sign-out view ends the session and records itself in the routing
        # audit log instead (cya.accounts.signin.record_offboarding), with the Administrator as
        # the actor and the offboarding as the target (Codex on PR #508).
        session = self.session()
        session[SESSION_USER_KEY] = str(self.administrator.pk)
        before = len(self.events("OFFBOARDING_SIGN_OUT"))
        signed_out = self.send(
            "post", SIGN_OUT_PATH, user=self.administrator, view=sign_out, session=session
        )
        self.assertEqual(signed_out.status_code, 200, signed_out.content)
        self.assertNotIn(SESSION_USER_KEY, session)
        self.assertNotIn(SESSION_AGENCY_KEY, session)
        events = self.events("OFFBOARDING_SIGN_OUT")
        self.assertEqual(len(events), before + 1)
        event = events[-1]
        self.assertEqual(
            (event.actor_kind, event.actor_id, event.outcome),
            (RoutingAuditEvent.AGENCY_USER, str(self.administrator.pk), "SUCCEEDED"),
        )
        self.assertEqual((event.target_type, event.target_id), ("agency_offboarding", self.row.pk))
        self.assertEqual(str(event.agency_id), str(self.agency.pk))

    def assert_active(self):
        self.assertEqual(self.state(), Agency.ACTIVE)
        before = int(self.send(user=self.administrator).content)
        self.assert_served(self.send("post", user=self.crew), str(before + 1))

    def test_active_offboarding_then_the_drop_closes_the_agency(self):
        self.assert_active()
        self.start()
        self.assertEqual(self.state(), Agency.OFFBOARDING)
        self.assert_read_only()
        # Its database stays at the code's schema while it is read: the maintenance commands
        # include it, the recurring jobs do not.
        self.assertIn(self.agency, selected_agencies(None, True, True))
        self.assertNotIn(self.agency, selected_agencies(None, True, False))
        self.migrate()
        self.assert_served(self.send(user=self.administrator))
        # The job sends every warning, then drops the database once it is due.
        self.run_job(self.due - DAY)
        self.assertEqual(self.warnings(), [1, 7, 14, 30])
        result = self.run_job(self.due + timedelta(minutes=5))
        self.assertEqual((result.dropped, result.alerts), (1, []))
        self.assertEqual(self.state(), Agency.CLOSED)
        self.assertFalse(self.exists(self.physical))
        end = AgencyOffboardingEnd.objects.using(ROUTING_ALIAS).get(offboarding=self.row)
        self.assertEqual(end.outcome, AgencyOffboardingEnd.DROPPED)
        # Closed: a session naming it is cleared and refused; nothing selects it again.
        session = self.session()
        refused = self.send(user=self.administrator, session=session)
        self.assertEqual(refused.status_code, 403)
        self.assertNotIn(SESSION_AGENCY_KEY, session)
        self.assertNotIn(self.agency, selected_agencies(None, True, True))
        with schema.request_lease(str(self.agency.pk)) as live:
            self.assertIsNone(live)

    def test_offboarding_once_due_is_refused_before_the_drop_runs(self):
        self.start(now=timezone.now() - timedelta(days=91))
        session = self.session()
        self.assertEqual(self.send(user=self.administrator, session=session).status_code, 403)
        self.assertNotIn(SESSION_AGENCY_KEY, session)
        self.assertEqual(self.state(), Agency.OFFBOARDING)

    def test_cancelled_offboarding_returns_the_agency_to_active(self):
        self.assert_active()
        self.start()
        self.assert_read_only()
        self.cancel()
        self.assert_active()
        # The job finds nothing to do for it, even after the cancelled drop would have been due.
        result = self.run_job(self.due + DAY)
        self.assertEqual((result.dropped, result.warnings_sent), (0, 0))
        self.assertTrue(self.exists(self.physical))
        self.assert_active()

    def test_a_migration_fences_the_agency_and_lowers_the_fence_when_it_succeeds(self):
        self.assert_active()
        generation = schema.fence_of(str(self.agency.pk))[1]
        seen = {}
        real_call_command = for_agencies.call_command

        def during_migrate(*args, **kwargs):
            # Inside the migration, under the agency's lock: the fence is up (its holder is the
            # migration), so a request is refused rather than reaching the database.
            seen["fence"] = schema.fence_holder(str(self.agency.pk))
            seen["response"] = self.send(user=self.administrator)
            return real_call_command(*args, **kwargs)

        with mock.patch.object(for_agencies, "call_command", during_migrate):
            self.migrate()
        self.assertEqual(seen["fence"], (True, schema.FENCE_MIGRATE))
        self.assertEqual(
            (seen["response"].status_code, seen["response"].content.decode()), (503, UPGRADING)
        )
        maintenance, after = schema.fence_of(str(self.agency.pk))
        # Raised and lowered: two changes, each a new generation, so no process keeps a schema
        # pass from before the migration.
        self.assertEqual((maintenance, after), (False, generation + 2))
        self.assertEqual(schema.fence_holder(str(self.agency.pk)), (False, ""))
        self.assertFalse(schema.schema_behind(schema.recorded_migrations(self.agency.pk, after)))
        self.assert_active()

    def test_a_failed_migration_leaves_the_fence_up_until_a_retry_succeeds(self):
        def failing(*args, **kwargs):
            raise RuntimeError("injected")

        with mock.patch.object(for_agencies, "call_command", failing):
            with self.assertRaisesMessage(CommandError, "migrate failed for 1 agency"):
                self.migrate()
        self.assertEqual(schema.fence_holder(str(self.agency.pk)), (True, schema.FENCE_MIGRATE))
        response = self.send(user=self.administrator)
        self.assertEqual((response.status_code, response.content.decode()), (503, UPGRADING))
        # The retry finds its own (MIGRATE) fence still up, migrates, and lowers it.
        self.migrate()
        self.assertEqual(schema.fence_holder(str(self.agency.pk)), (False, ""))
        self.assert_active()

    # Between a request's selection and its lease (TEN-11, TEN-14).

    @contextmanager
    def before_the_lease(self, change):
        """Run change once, after the request selected the agency and before its lease."""
        real_lease = middleware.request_lease
        leases = []

        @contextmanager
        def lease(agency_id):
            if not leases:
                change()
            leases.append(agency_id)
            with real_lease(agency_id) as live:
                yield live

        with mock.patch.object(middleware, "request_lease", lease):
            yield leases

    def test_offboarding_started_after_selection_is_selected_again_as_offboarding(self):
        """SelectionChanged: the selection is made once more, and the request gets TEN-14's rules."""
        seen = []

        def view(request):
            seen.append(request.cya_offboarding_id)
            return _organizations(request)

        with self.before_the_lease(self.start) as leases:
            self.assert_served(self.send(user=self.administrator, view=view))
        self.assertEqual(len(leases), 2)
        self.assertEqual(seen, [str(self.row.pk)])
        self.cancel()
        with self.before_the_lease(self.start) as leases:
            response = self.send("post", user=self.administrator, view=view)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(leases), 2)

    def test_a_cancellation_after_selection_is_selected_again_as_active(self):
        self.start()
        seen = []

        def view(request):
            seen.append(request.cya_offboarding_id)
            return _organizations(request)

        with self.before_the_lease(self.cancel) as leases:
            response = self.send("post", user=self.crew, view=view)
        self.assert_served(response)
        self.assertEqual((len(leases), seen), (2, [None]))

    def test_a_fence_raised_after_selection_refuses_without_selecting_again(self):
        """A fence is not a SelectionChanged: the request is refused (503), not retried."""
        agency_id = str(self.agency.pk)
        with self.before_the_lease(lambda: schema.set_maintenance(agency_id, True)) as leases:
            response = self.send(user=self.administrator)
        self.assertEqual((response.status_code, response.content.decode()), (503, UPGRADING))
        self.assertEqual(len(leases), 1)
        schema.set_maintenance(agency_id, False)
        self.assert_active()


@skipUnless(os.environ.get("CYA_DB_SECURITY_TESTS") == "1", "requires disposable DBA principal")
class ProvisioningScenarioTests(AgencyRequests, RoutingAuditCleanup, TransactionTestCase):
    """A provisioning request that fails at a step, is retried and is then served (TEN-10).

    Real provisioning, as test_provisioning runs it: CREATE USER needs the security lane.
    """

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        from cya.routing.test_provisioning import HOST, ProvisioningTests, _clone_schema

        self.host = HOST
        self.admin = make_admin()
        self.directory = __import__("tempfile").mkdtemp()
        os.chmod(self.directory, 0o711 if os.geteuid() == 0 else 0o700)
        self.addCleanup(__import__("shutil").rmtree, self.directory, ignore_errors=True)
        settings = override_settings(
            CYA_DATABASE_ROLE="schema_owner", CYA_AGENCY_CREDENTIALS_DIR=self.directory
        )
        settings.enable()
        self.addCleanup(settings.disable)
        for patcher in (
            mock.patch.object(provisioning, "migrate_database", _clone_schema),
            mock.patch.object(provisioning.time, "sleep"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.service_user = ProvisioningTests.owner(self)[0]
        schema.forget()
        self.addCleanup(schema.forget)

    def remove_agency(self, agency_id):
        from cya.routing import names

        name = names.database_name(agency_id)
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{physical_name(name)}`")
            cursor.execute(
                "DROP USER IF EXISTS %s@%s", [provisioning.runtime_username(agency_id), self.host]
            )
        Agency.objects.using(ROUTING_ALIAS).filter(pk=agency_id).delete()

    def run_job(self):
        return provisioning_job.run(runtime_host=self.host, service_user=self.service_user)

    def test_a_failed_request_is_retried_and_its_agency_is_served(self):
        row = provisioning_requests.submit(
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            name="Example Agency",
            time_zone="America/New_York",
            admin_email="admin@agency.example",
            synthetic=False,
            modules=("vehicle_checks",),
        )
        provisioning_job.approve(row.pk, label="Ops: scenario")
        agency_id = str(row.agency_id)
        self.addCleanup(self.remove_agency, agency_id)
        real_write = provisioning.write_credentials

        def failing(*args, **kwargs):
            real_write(*args, **kwargs)
            raise RuntimeError("injected")

        # A step fails after doing its work: the undo removes everything and the request fails.
        with mock.patch.object(provisioning, "write_credentials", failing):
            self.assertEqual(self.run_job().counts, {"FAILED": 1})
        self.assertFalse(Agency.objects.using(ROUTING_ALIAS).filter(pk=agency_id).exists())
        # Retried, it keeps its approval and its agency id, and completes.
        provisioning_requests.retry(str(row.pk), actor_id=str(self.admin.pk), operation_id=new_id())
        self.assertEqual(self.run_job().counts, {"DONE": 1})
        refreshed = ProvisioningRequest.objects.using(ROUTING_ALIAS).get(pk=row.pk)
        self.assertEqual(refreshed.state, ProvisioningRequest.DONE)
        self.agency = Agency.objects.using(ROUTING_ALIAS).get(pk=agency_id)
        self.assertEqual((self.agency.state, self.agency.maintenance), (Agency.ACTIVE, False))
        # Served: its record covers the code's migrations, so the first request passes the check.
        self.assert_served(self.send())
