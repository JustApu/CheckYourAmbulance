"""Recovering an agency's Administrator access (issue #453; owner decisions 2026-12-06).

Covers the shared service, the server command and the console form: who may run it, what it
changes in the agency, what it records in both audit logs, and that a retry never makes a second
change.
"""

import io
import threading
import time
from contextlib import contextmanager
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import DatabaseError, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.authorization.backend import load_state
from cya.authorization.models import RoleGrant
from cya.authorization.persistence import DatabaseRoleBackend
from cya.authorization.policy import Role
from cya.authorization.roles import grant_initial_crew
from cya.core.models import AuditEvent, CommandReceipt
from cya.routing import agency_admin_recovery as recovery
from cya.routing import domains, names
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    AgencyDomain,
    RoutingAuditEvent,
    RoutingAuditOutbox,
)
from cya.routing.schema import code_migrations
from cya.routing.test_troubleshoot_scope import admin_client, make_admin
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_AGENCY_ID

REASON = "Both Administrators left the agency."
EMAIL = "chief@ems.example.test"


@contextmanager
def lost_routing_commit():
    """The agency commits; the routing transaction then rolls back."""
    real_lease = recovery.request_lease

    @contextmanager
    def lease_lost_at_commit(agency_id):
        with real_lease(agency_id) as live:
            yield live
            raise DatabaseError("routing commit lost")

    with mock.patch.object(recovery, "request_lease", lease_lost_at_commit):
        yield


class RecoveryCase(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.agency = Agency.objects.using(ROUTING_ALIAS).create(
            id=TEST_AGENCY_ID,
            name="Agency 453 for tests",
            database_name=names.database_name(TEST_AGENCY_ID),
            applied_migrations=[list(pair) for pair in sorted(code_migrations())],
        )
        self.domain = AgencyDomain.objects.using(ROUTING_ALIAS).create(
            id=new_id(),
            agency=self.agency,
            domain="ems.example.test",
            verification_token="t" * 32,
            verified_at=timezone.now(),
        )
        self.org = Organization.objects.create(
            id=TEST_AGENCY_ID, name="Agency 453 for tests", station_zone="UTC"
        )
        self.admin = make_admin()

    def tearDown(self):
        # TRUNCATE (reset_sequences): users refuse DELETE (they keep attribution).
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def recover(self, email=EMAIL, *, actor=None, operation_id=None, reason=REASON, **kwargs):
        return recovery.recover_agency_administrator(
            agency_id=TEST_AGENCY_ID,
            email=email,
            reason=reason,
            actor=actor or RoutingActor.system_admin(str(self.admin.pk)),
            operation_id=operation_id or new_id(),
            **kwargs,
        )

    def roles(self, user_id):
        user = User.objects.get(pk=user_id)
        return set(load_state(DatabaseRoleBackend(), user).grants)

    def writes(self):
        return (
            User.objects.count(),
            RoleGrant.objects.count(),
            CommandReceipt.objects.count(),
            AuditEvent.objects.count(),
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(),
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).count(),
        )

    def crew(self, email, *, bound=True, active=True):
        from django.db import transaction

        with transaction.atomic():
            user = User.objects.create(
                organization=self.org,
                idp_issuer="https://accounts.google.com" if bound else None,
                idp_subject=f"subject-{new_id()}" if bound else None,
                email=email,
                display_name="Crew",
                active=active,
            )
            if active:
                grant_initial_crew(user=user, command_id=new_id())
        return user


class RecoveryServiceTests(RecoveryCase):
    def test_a_new_email_gets_an_unbound_crew_and_administrator_account(self):
        result = self.recover()
        self.assertTrue(result.created)
        self.assertFalse(result.replayed)
        user = User.objects.get(pk=result.user_id)
        self.assertEqual(user.email, EMAIL)
        self.assertIsNone(user.idp_subject)
        self.assertTrue(user.active)
        self.assertEqual(self.roles(user.pk), {Role.CREW, Role.ADMINISTRATOR})
        receipt = CommandReceipt.objects.get(command_type=recovery.COMMAND_TYPE)
        self.assertEqual(receipt.service_identity, recovery.SERVICE_IDENTITY)
        self.assertIsNone(receipt.actor_user_id)
        self.assertEqual(
            set(RoleGrant.objects.filter(user=user).values_list("command_id", flat=True)),
            {receipt.pk},
        )
        audit = AuditEvent.objects.get(action=recovery.COMMAND_TYPE)
        self.assertEqual(str(audit.target_id), result.user_id)
        values = audit.new_snapshot["values"]
        self.assertEqual(
            values, {"granted": ["CREW", "ADMINISTRATOR"], "created": True, "bound": False}
        )
        self.assertNotIn(EMAIL, str(audit.new_snapshot))

    def test_the_routing_event_names_the_actor_and_reason_and_is_delivered(self):
        result = self.recover()
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action=recovery.ACTION)
        self.assertEqual(event.actor_kind, "SYSTEM_ADMIN")
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertEqual(str(event.agency_id), TEST_AGENCY_ID)
        self.assertEqual(event.target_type, "agency_user")
        self.assertEqual(str(event.target_id), result.user_id)
        self.assertEqual(event.new_snapshot["reason"], REASON)
        # The agency's Administrators see who acted; they cannot read the routing database.
        self.assertEqual(event.new_snapshot["administrator_email"], self.admin.email)
        self.assertNotIn(EMAIL, str(event.new_snapshot))
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event=event).exists()
        )

    def test_an_existing_active_account_is_granted_administrator(self):
        user = self.crew("Chief@EMS.example.test")
        result = self.recover()
        self.assertFalse(result.created)
        self.assertEqual(result.user_id, str(user.pk))
        self.assertEqual(self.roles(user.pk), {Role.CREW, Role.ADMINISTRATOR})
        self.assertEqual(User.objects.count(), 1)
        audit = AuditEvent.objects.get(action=recovery.COMMAND_TYPE)
        self.assertEqual(
            audit.new_snapshot["values"],
            {"granted": ["ADMINISTRATOR"], "created": False, "bound": True},
        )

    def test_a_retry_with_the_same_operation_changes_nothing_more(self):
        operation_id = new_id()
        first = self.recover(operation_id=operation_id)
        before = self.writes()
        again = self.recover(operation_id=operation_id)
        self.assertTrue(again.replayed)
        self.assertEqual(again.user_id, first.user_id)
        self.assertEqual(self.writes(), before)

    def test_a_retry_after_the_routing_record_failed_records_it_once(self):
        operation_id = new_id()
        real_lease = recovery.request_lease

        @contextmanager
        def lease_lost_at_commit(agency_id):
            # The agency has committed; the routing transaction then rolls back.
            with real_lease(agency_id) as live:
                yield live
                raise DatabaseError("routing commit lost")

        with (
            mock.patch.object(recovery, "request_lease", lease_lost_at_commit),
            self.assertRaises(DatabaseError),
        ):
            self.recover(operation_id=operation_id)
        # The agency's change committed; the routing record did not.
        user = User.objects.get(email=EMAIL)
        self.assertEqual(RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(), 0)
        # Another administrator retrying the same request is refused: the agency's receipt binds
        # the actor, so the original grant is never attributed to someone else.
        other = make_admin()
        before = self.writes()
        with self.assertRaisesMessage(recovery.RecoveryRefused, "operation_id_conflict"):
            self.recover(operation_id=operation_id, actor=RoutingActor.system_admin(str(other.pk)))
        with self.assertRaisesMessage(recovery.RecoveryRefused, "operation_id_conflict"):
            self.recover(operation_id=operation_id, actor=RoutingActor.operator("someone else"))
        self.assertEqual(self.writes(), before)
        again = self.recover(operation_id=operation_id)
        self.assertTrue(again.replayed)
        self.assertEqual(again.user_id, str(user.pk))
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action=recovery.ACTION)
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(
            CommandReceipt.objects.filter(command_type="RECOVER_ADMINISTRATOR").count(), 1
        )
        self.assertEqual(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(action=recovery.ACTION).count(),
            1,
        )

    def test_the_same_operation_for_another_request_is_refused(self):
        operation_id = new_id()
        self.recover(operation_id=operation_id)
        before = self.writes()
        for kwargs in ({"email": "other@ems.example.test"}, {"reason": "Another reason."}):
            with self.subTest(**kwargs):
                with self.assertRaisesMessage(recovery.RecoveryRefused, "operation_id_conflict"):
                    self.recover(operation_id=operation_id, **kwargs)
        other = make_admin()
        with self.assertRaisesMessage(recovery.RecoveryRefused, "operation_id_conflict"):
            self.recover(operation_id=operation_id, actor=RoutingActor.system_admin(str(other.pk)))
        self.assertEqual(self.writes(), before)

    def test_an_operation_id_held_by_another_routing_request_writes_nothing(self):
        operation_id = new_id()
        domains.add_domain(
            "other.example.test",
            agency_id=TEST_AGENCY_ID,
            actor_id=str(self.admin.pk),
            operation_id=operation_id,
        )
        before = self.writes()
        with self.assertRaisesMessage(recovery.RecoveryRefused, "operation_id_conflict"):
            self.recover(operation_id=operation_id)
        self.assertEqual(self.writes(), before)
        self.assertFalse(User.objects.filter(email=EMAIL).exists())

    def lose_routing_commit(self, operation_id):
        """Recover, with the routing transaction rolling back after the agency committed."""
        real_lease = recovery.request_lease

        @contextmanager
        def lease_lost_at_commit(agency_id):
            with real_lease(agency_id) as live:
                yield live
                raise DatabaseError("routing commit lost")

        with (
            mock.patch.object(recovery, "request_lease", lease_lost_at_commit),
            self.assertRaises(DatabaseError),
        ):
            self.recover(operation_id=operation_id)
        self.assertEqual(RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(), 0)
        return User.objects.get(email=EMAIL)

    def assert_restored(self, operation_id, user):
        again = self.recover(operation_id=operation_id)
        self.assertTrue(again.replayed)
        self.assertEqual(again.user_id, str(user.pk))
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action=recovery.ACTION)
        self.assertEqual(str(event.operation_id), operation_id)
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertEqual(
            CommandReceipt.objects.filter(command_type="RECOVER_ADMINISTRATOR").count(), 1
        )

    def test_a_lost_routing_record_is_restored_after_the_domain_is_removed(self):
        operation_id = new_id()
        user = self.lose_routing_commit(operation_id)
        domains.remove_domain(
            str(self.domain.pk), actor_id=str(make_admin().pk), operation_id=new_id()
        )
        with self.assertRaisesMessage(recovery.RecoveryRefused, "domain_not_verified"):
            self.recover()
        self.assert_restored(operation_id, user)

    def test_a_lost_routing_record_is_restored_after_the_administrator_is_deactivated(self):
        operation_id = new_id()
        user = self.lose_routing_commit(operation_id)
        self.admin.active = False
        self.admin.deactivated_at = timezone.now()
        self.admin.save(using=ROUTING_ALIAS)
        with self.assertRaisesMessage(recovery.RecoveryRefused, "system_admin_actor_inactive"):
            self.recover()
        self.assert_restored(operation_id, user)

    def test_a_lost_routing_record_is_restored_while_the_agency_is_suspended(self):
        # Replaying a committed request grants nothing new, so a suspended agency still restores
        # its routing record (Codex, PR #454 comment 7471781649); a fenced agency takes no
        # request, a replay included, and restores it once the fence lifts.
        operation_id = new_id()
        user = self.lose_routing_commit(operation_id)
        agencies = Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID)
        agencies.update(state=Agency.SUSPENDED, maintenance=True)
        with self.assertRaisesMessage(recovery.RecoveryRefused, "agency_unavailable"):
            self.recover(operation_id=operation_id)
        self.assertEqual(RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(), 0)
        agencies.update(maintenance=False)
        before = self.writes()
        with self.assertRaisesMessage(recovery.RecoveryRefused, "agency_not_active"):
            self.recover("new@ems.example.test")
        self.assertEqual(self.writes(), before)
        self.assert_restored(operation_id, user)

    def test_an_agency_suspended_before_the_lease_refuses_a_new_request(self):
        # The state is read again under the lease's shared lock, which a suspension waits for
        # (Codex, PR #454 comment 7471934385).
        real_lease = recovery.request_lease

        @contextmanager
        def suspend_then_lease(agency_id):
            Agency.objects.using(ROUTING_ALIAS).filter(pk=agency_id).update(state=Agency.SUSPENDED)
            with real_lease(agency_id) as live:
                yield live

        before = self.writes()
        with (
            mock.patch.object(recovery, "request_lease", suspend_then_lease),
            self.assertRaisesMessage(recovery.RecoveryRefused, "agency_not_active"),
        ):
            self.recover()
        self.assertEqual(self.writes(), before)
        self.assertFalse(User.objects.filter(email=EMAIL).exists())

    def test_a_domain_removed_before_the_lease_is_refused(self):
        real_lease = recovery.request_lease

        @contextmanager
        def remove_then_lease(agency_id):
            domains.remove_domain(
                str(self.domain.pk), actor_id=str(self.admin.pk), operation_id=new_id()
            )
            with real_lease(agency_id) as live:
                yield live

        before = self.writes()
        with (
            mock.patch.object(recovery, "request_lease", remove_then_lease),
            self.assertRaisesMessage(recovery.RecoveryRefused, "domain_not_verified"),
        ):
            self.recover()
        # Only the removal's own routing event and outbox row were written.
        after = self.writes()
        self.assertEqual(after[:4], before[:4])
        self.assertEqual(after[4:], (before[4] + 1, before[5] + 1))

    def test_removing_the_domain_waits_for_a_recovery_in_progress(self):
        from cya.core import audit_repository

        inside, finished = threading.Event(), {}
        real_append = audit_repository.append_receipt
        # A different system administrator removes the domain, so the two paths share no
        # administrator row lock: only the AgencyDomain row lock orders them (Codex, PR #454
        # comment 7471533384).
        remover = make_admin()

        def slow_append(**kwargs):
            inside.set()
            time.sleep(1.0)
            return real_append(**kwargs)

        def remove():
            try:
                inside.wait(10)
                domains.remove_domain(
                    str(self.domain.pk), actor_id=str(remover.pk), operation_id=new_id()
                )
                finished["removed"] = time.monotonic()
            finally:
                connections.close_all()

        thread = threading.Thread(target=remove)
        thread.start()
        with mock.patch("cya.core.audit_repository.append_receipt", slow_append):
            result = self.recover()
        done = time.monotonic()
        thread.join(15)
        self.assertTrue(result.created)
        self.assertIn("removed", finished)
        self.assertGreaterEqual(finished["removed"], done - 0.05)
        self.assertFalse(
            AgencyDomain.objects.using(ROUTING_ALIAS).filter(pk=self.domain.pk).exists()
        )

    def test_refusals_change_nothing(self):
        self.crew("both@ems.example.test")
        self.crew("both@ems.example.test", bound=False)
        self.crew("gone@ems.example.test", active=False)
        self.crew("done@ems.example.test")
        self.recover("done@ems.example.test")
        inactive_admin = make_admin()
        inactive_admin.active = False
        inactive_admin.deactivated_at = timezone.now()
        inactive_admin.save(using=ROUTING_ALIAS)
        before = self.writes()
        cases = [
            ("both@ems.example.test", {}, "email_ambiguous"),
            ("gone@ems.example.test", {}, "account_inactive"),
            ("done@ems.example.test", {}, "already_administrator"),
            ("chief@other.example.test", {}, "domain_not_verified"),
            ("not an email", {}, "invalid_email"),
            (EMAIL, {"reason": "   "}, "invalid_reason"),
            (EMAIL, {"reason": "x" * 121}, "invalid_reason"),
            (EMAIL, {"operation_id": "not-a-uuid"}, "invalid_operation"),
            (
                EMAIL,
                {"actor": RoutingActor.system_admin(str(inactive_admin.pk))},
                "system_admin_actor_inactive",
            ),
        ]
        for email, kwargs, code in cases:
            with self.subTest(code=code, email=email):
                with self.assertRaisesMessage(recovery.RecoveryRefused, code):
                    self.recover(email, **kwargs)
        self.assertEqual(self.writes(), before)

    def test_a_fenced_or_inactive_agency_is_refused(self):
        before = self.writes()
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(maintenance=True)
        with self.assertRaisesMessage(recovery.RecoveryRefused, "agency_unavailable"):
            self.recover()
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(
            maintenance=False, state=Agency.SUSPENDED
        )
        with self.assertRaisesMessage(recovery.RecoveryRefused, "agency_not_active"):
            self.recover()
        self.assertEqual(self.writes(), before)

    def test_a_dry_run_writes_nothing(self):
        before = self.writes()
        result = self.recover(dry_run=True)
        self.assertTrue(result.dry_run)
        self.assertTrue(result.created)
        self.assertEqual(self.writes(), before)


class RecoveryCommandTests(RecoveryCase):
    def run_command(self, *args):
        out = io.StringIO()
        call_command("recover_agency_administrator", *args, stdout=out)
        return out.getvalue()

    def complete(self, operation_id, reason="The routing record was lost."):
        with mock.patch.dict("os.environ", {"SUDO_USER": "opsperson"}):
            return self.run_command(
                "--agency", TEST_AGENCY_ID, "--complete-operation", operation_id, "--reason", reason
            )

    def test_completing_restores_a_lost_routing_record_under_the_deactivated_admin(self):
        operation_id = new_id()
        with lost_routing_commit(), self.assertRaises(DatabaseError):
            self.recover(operation_id=operation_id)
        self.admin.active = False
        self.admin.deactivated_at = timezone.now()
        self.admin.save(using=ROUTING_ALIAS)
        before = self.writes()
        self.assertIn("Routing record restored", self.complete(operation_id))
        after = self.writes()
        # No agency write: only the routing event and its outbox row.
        self.assertEqual(after[:4], before[:4])
        self.assertEqual(after[4:], (before[4] + 1, before[5] + 1))
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action=recovery.ACTION)
        self.assertEqual(str(event.operation_id), operation_id)
        self.assertEqual(event.actor_kind, "SYSTEM_ADMIN")
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertEqual(event.new_snapshot["reason"], REASON)
        self.assertEqual(
            event.new_snapshot["repaired_by"], "recover_agency_administrator by opsperson"
        )
        self.assertEqual(event.new_snapshot["repair_reason"], "The routing record was lost.")
        self.assertIn("Already recorded", self.complete(operation_id))
        self.assertEqual(self.writes(), after)
        # The deactivated administrator still cannot make a new request.
        with self.assertRaisesMessage(recovery.RecoveryRefused, "system_admin_actor_inactive"):
            self.recover("another@ems.example.test")
        self.assertEqual(self.writes(), after)

    def test_completing_refuses_without_a_committed_request_or_while_fenced(self):
        operation_id = new_id()
        with lost_routing_commit(), self.assertRaises(DatabaseError):
            self.recover(operation_id=operation_id)
        before = self.writes()
        with self.assertRaisesMessage(CommandError, "no committed recovery"):
            self.complete(new_id())
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(maintenance=True)
        with self.assertRaisesMessage(CommandError, "under maintenance"):
            self.complete(operation_id)
        with self.assertRaisesMessage(CommandError, "takes only --agency and --reason"):
            self.run_command(
                "--agency",
                TEST_AGENCY_ID,
                "--complete-operation",
                operation_id,
                "--reason",
                REASON,
                "--email",
                EMAIL,
            )
        self.assertEqual(self.writes(), before)

    def test_completing_refuses_an_operation_id_recorded_for_something_else(self):
        operation_id = new_id()
        with lost_routing_commit(), self.assertRaises(DatabaseError):
            self.recover(operation_id=operation_id)
        # Another change took the operation id in the routing log.
        domains.remove_domain(
            str(self.domain.pk), actor_id=str(self.admin.pk), operation_id=operation_id
        )
        before = self.writes()
        with self.assertRaisesMessage(CommandError, "used for a different request"):
            self.complete(operation_id)
        self.assertEqual(self.writes(), before)

    def test_completing_refuses_a_matching_event_with_another_outcome(self):
        operation_id = new_id()
        with lost_routing_commit(), self.assertRaises(DatabaseError):
            self.recover(operation_id=operation_id)
        body = CommandReceipt.objects.get(command_type="RECOVER_ADMINISTRATOR").response_body
        # The same action, actor, target and request, but recorded as denied.
        with transaction.atomic(using=ROUTING_ALIAS):
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(str(self.admin.pk)),
                action=recovery.ACTION,
                target=("agency_user", body["user_id"]),
                prior=None,
                new={
                    "user_id": body["user_id"],
                    "created": body["created"],
                    "role": "ADMINISTRATOR",
                    "reason": REASON,
                },
                agency=TEST_AGENCY_ID,
                outcome="DENIED",
                reason_code="TEST",
            )
        before = self.writes()
        with self.assertRaisesMessage(CommandError, "used for a different request"):
            self.complete(operation_id)
        with self.assertRaisesMessage(recovery.RecoveryRefused, "operation_id_conflict"):
            self.recover(operation_id=operation_id)
        self.assertEqual(self.writes(), before)

    def test_completing_a_recorded_operation_changes_nothing(self):
        operation_id = new_id()
        self.recover(operation_id=operation_id)
        before = self.writes()
        self.assertIn("Already recorded", self.complete(operation_id))
        self.assertEqual(self.writes(), before)

    def test_the_command_records_the_operator_and_reason(self):
        with mock.patch.dict("os.environ", {"SUDO_USER": "opsperson"}):
            out = self.run_command("--agency", TEST_AGENCY_ID, "--email", EMAIL, "--reason", REASON)
        self.assertIn("Recovery recorded", out)
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action=recovery.ACTION)
        self.assertEqual(event.actor_kind, "OPERATOR")
        self.assertEqual(event.actor_label, "recover_agency_administrator by opsperson")
        self.assertEqual(event.new_snapshot["reason"], REASON)
        self.assertEqual(self.roles(User.objects.get().pk), {Role.CREW, Role.ADMINISTRATOR})

    def test_the_dry_run_and_refusals_write_nothing(self):
        before = self.writes()
        out = self.run_command(
            "--agency", TEST_AGENCY_ID, "--email", EMAIL, "--reason", REASON, "--dry-run"
        )
        self.assertIn("Dry run", out)
        with self.assertRaisesMessage(CommandError, "not on a domain verified"):
            self.run_command(
                "--agency", TEST_AGENCY_ID, "--email", "a@other.example.test", "--reason", REASON
            )
        with self.assertRaisesMessage(CommandError, "--reason must contain"):
            self.run_command("--agency", TEST_AGENCY_ID, "--email", EMAIL, "--reason", " ")
        self.assertEqual(self.writes(), before)

    def test_a_retry_with_the_printed_operation_id_changes_nothing_more(self):
        operation_id = new_id()
        args = (
            "--agency",
            TEST_AGENCY_ID,
            "--email",
            EMAIL,
            "--reason",
            REASON,
            "--operation-id",
            operation_id,
        )
        with mock.patch.dict("os.environ", {"SUDO_USER": "opsperson"}):
            self.run_command(*args)
            before = self.writes()
            out = self.run_command(*args)
        self.assertIn("already done by this operation", out)
        self.assertEqual(self.writes(), before)


class RecoveryConsoleTests(RecoveryCase):
    def setUp(self):
        super().setUp()
        self.client = admin_client(self.admin)
        self.path = f"/system-admin/agencies/{TEST_AGENCY_ID}/recover-administrator/"

    def test_the_agency_page_links_the_form_and_the_form_lists_verified_domains(self):
        page = self.client.get(f"/system-admin/agencies/{TEST_AGENCY_ID}/")
        self.assertContains(page, self.path)
        form = self.client.get(self.path)
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, "ems.example.test")
        self.assertContains(form, "<h1>", count=1)

    def test_submitting_the_form_recovers_and_resubmitting_changes_nothing(self):
        data = {"email": EMAIL, "reason": REASON, "operation_id": new_id()}
        response = self.client.post(self.path, data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Recorded.")
        before = self.writes()
        again = self.client.post(self.path, data)
        self.assertContains(again, "Recorded.")
        self.assertEqual(self.writes(), before)
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action=recovery.ACTION)
        self.assertEqual(str(event.actor_id), str(self.admin.pk))

    def test_a_refusal_shows_the_form_again_with_the_same_operation(self):
        operation_id = new_id()
        response = self.client.post(
            self.path,
            {"email": "a@other.example.test", "reason": REASON, "operation_id": operation_id},
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "not on a domain verified", status_code=409)
        self.assertContains(response, operation_id, status_code=409)
        self.assertEqual(User.objects.count(), 0)

    def test_an_unknown_or_suspended_agency_is_not_found(self):
        self.assertEqual(
            self.client.get(
                f"/system-admin/agencies/{new_id()}/recover-administrator/"
            ).status_code,
            404,
        )
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.SUSPENDED)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        response = self.client.post(
            self.path, {"email": EMAIL, "reason": REASON, "operation_id": new_id()}
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.post(
            self.path, {"email": EMAIL, "reason": REASON, "operation_id": "not-an-id"}
        )
        self.assertEqual(response.status_code, 404)
        # Refused before the lease, too: nothing about the agency is shown.
        for data in ({"email": "not an email", "reason": REASON}, {"email": EMAIL, "reason": ""}):
            response = self.client.post(self.path, {**data, "operation_id": new_id()})
            self.assertEqual(response.status_code, 404)
            self.assertNotContains(response, "ems.example.test", status_code=404)
        self.assertEqual(User.objects.count(), 0)

    def test_an_operation_id_spent_on_another_request_comes_back_fresh(self):
        operation_id = new_id()
        data = {"email": EMAIL, "reason": REASON, "operation_id": operation_id}
        self.assertEqual(self.client.post(self.path, data).status_code, 200)
        response = self.client.post(self.path, {**data, "reason": "Another reason."})
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "used for a different request", status_code=409)
        self.assertNotContains(response, operation_id, status_code=409)

    def test_a_retry_while_suspended_restores_a_lost_routing_record(self):
        data = {"email": EMAIL, "reason": REASON, "operation_id": new_id()}
        real_lease = recovery.request_lease

        @contextmanager
        def lease_lost_at_commit(agency_id):
            with real_lease(agency_id) as live:
                yield live
                raise DatabaseError("routing commit lost")

        with mock.patch.object(recovery, "request_lease", lease_lost_at_commit):
            response = self.client.post(self.path, data)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(), 0)
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.SUSPENDED)
        self.assertEqual(self.client.get(self.path).status_code, 404)
        again = self.client.post(self.path, data)
        self.assertContains(again, "Recorded.")
        event = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(action=recovery.ACTION)
        self.assertEqual(str(event.actor_id), str(self.admin.pk))
        self.assertEqual(User.objects.filter(email=EMAIL).count(), 1)

    def test_a_deactivated_admin_is_signed_out_and_cannot_retry(self):
        # Through SystemAdministratorMiddleware: the console never serves an inactive
        # administrator, so the operator completes such a request (RecoveryCommandTests).
        data = {"email": EMAIL, "reason": REASON, "operation_id": new_id()}
        with lost_routing_commit():
            self.assertEqual(self.client.post(self.path, data).status_code, 503)
        self.admin.active = False
        self.admin.deactivated_at = timezone.now()
        self.admin.save(using=ROUTING_ALIAS)
        before = self.writes()
        for attempt in (data, {**data, "operation_id": new_id()}):
            response = self.client.post(self.path, attempt)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], "/system-admin/sign-in/")
        # Nothing in the agency, no outbox row and no recovery event. The middleware records the
        # first refusal, then clears the session, so the second request is simply signed out.
        after = self.writes()
        self.assertEqual(after[:4], before[:4])
        self.assertEqual(after[4:], (before[4] + 1, before[5]))
        refusal = RoutingAuditEvent.objects.using(ROUTING_ALIAS).get(
            action="SYSTEM_ADMIN_REQUEST", outcome="DENIED"
        )
        self.assertEqual(refusal.reason_code, "ADMINISTRATOR_INACTIVE")
        self.assertFalse(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(action=recovery.ACTION).exists()
        )

    def test_anonymous_requests_go_to_the_system_sign_in(self):
        from django.test import Client

        response = Client().post(
            self.path, {"email": EMAIL, "reason": REASON, "operation_id": new_id()}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/system-admin/sign-in/")
        self.assertEqual(User.objects.count(), 0)
