"""View as a user: opening, refusal, ending, the request log and the agency's list.

SPEC 12.0.0 TEN-8 and TEN-15; issue #415. The view-as pages themselves, their guards and route
marks are issues #413, #414, #416 and #417.
"""

import io
import uuid
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.db import DatabaseError, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import User
from cya.authorization.roles import grant_initial_crew
from cya.core.models import AuditEvent
from cya.routing import admin_lifecycle, names, troubleshoot
from cya.routing import troubleshoot_read as read
from cya.routing.audit import agency_audit_row
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    TroubleshootAccess,
    TroubleshootEnd,
    TroubleshootRequest,
)
from cya.routing.test_troubleshoot_scope import PREFIX, REASON, ScopeCase, make_admin
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_AGENCY_ID
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings


def grant_crew(user):
    with transaction.atomic():
        grant_initial_crew(user=user, command_id=str(uuid.uuid4()))


class ViewAsCase(ScopeCase):
    def setUp(self):
        super().setUp()
        # users[0] holds Crew; users[1] holds no role; inactive holds Crew but is deactivated.
        grant_crew(self.users[0])
        self.inactive = User.objects.create(
            organization=self.org,
            idp_issuer="https://accounts.google.com",
            idp_subject=f"subject-inactive-{new_id()}",
            email="gone@example.test",
            display_name="Gone",
        )
        grant_crew(self.inactive)
        User.objects.filter(pk=self.inactive.pk).update(active=False)

    def post_view_as(self, email, operation_id=None, **fields):
        return self.client.post(
            f"{PREFIX}open/",
            {
                "operation_id": operation_id or new_id(),
                "agency_id": TEST_AGENCY_ID,
                "scope_kind": "VIEW_AS",
                "reason": REASON,
                "email": email,
                **fields,
            },
        )

    def open_view_as(self, user=None, roles=("CREW",), administrator=None, now=None):
        return troubleshoot.open_access(
            administrator_id=str((administrator or self.admin).pk),
            agency_id=TEST_AGENCY_ID,
            scope_kind="VIEW_AS",
            scope_ids=[str((user or self.users[0]).pk)],
            target_roles=list(roles),
            reason=REASON,
            operation_id=new_id(),
            now=now,
        )

    def events(self, action, outcome=None):
        rows = RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(action=action)
        if outcome is not None:
            rows = rows.filter(outcome=outcome)
        return list(rows.order_by("recorded_at", "id"))

    def end_of(self, access):
        return TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=access.pk).first()


class ViewAsOpenTests(ViewAsCase):
    def test_custom_role_only_account_is_a_valid_inventory_target(self):
        with mock.patch(
            "cya.authorization.persistence.current_custom_role_ids",
            return_value={str(new_id())},
        ):
            code, user_id, roles = read.view_as_target(TEST_AGENCY_ID, self.users[1].email)
            self.assertIsNone(code)
            self.assertEqual(user_id, str(self.users[1].pk))
            self.assertEqual(roles, ["CUSTOM_ROLE"])
            access = troubleshoot.open_access(
                administrator_id=str(self.admin.pk),
                agency_id=TEST_AGENCY_ID,
                scope_kind="VIEW_AS",
                scope_ids=[user_id],
                target_roles=roles,
                reason=REASON,
                operation_id=new_id(),
            )
        self.assertEqual(access.target_roles, ["CUSTOM_ROLE"])

    def test_it_opens_for_one_active_user_with_a_role_matched_ignoring_case(self):
        response = self.post_view_as(" CREW0@Example.TEST ")
        # It lands on the target's own vehicle list (#417).
        self.assertRedirects(response, "/status/", fetch_redirect_response=False)
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        self.assertEqual(access.scope_kind, "VIEW_AS")
        self.assertEqual(access.scope_ids, [str(self.users[0].pk)])
        self.assertEqual(access.target_roles, ["CREW"])
        (event,) = self.events(troubleshoot.OPENED, "SUCCEEDED")
        self.assertEqual(event.new_snapshot["target_roles"], ["CREW"])
        self.assertEqual(str(event.agency_id), TEST_AGENCY_ID)
        self.assertTrue(
            RoutingAuditOutbox.objects.using(ROUTING_ALIAS).filter(event=event).exists()
        )
        self.assertNotIn("crew0", repr(event.new_snapshot).lower())
        self.assertNotIn("crew0", repr(access.__dict__).lower())
        # While it is open the console is refused (TEN-15, #417): the banner's End is the way out.
        self.assertEqual(self.client.get(PREFIX).status_code, 403)
        page = self.client.get("/status/")
        self.assertContains(page, 'class="view-as-banner"')
        end = reverse("system-admin-troubleshoot-end", args=[str(access.pk)])
        self.assertContains(page, f'action="{end}"')

    def test_an_agency_administrator_may_be_a_target(self):
        grant_crew(self.users[1])
        call_command(
            "bootstrap_administrator",
            organization=self.org.pk,
            user=self.users[1].pk,
            stdout=io.StringIO(),
        )
        self.assertRedirects(
            self.post_view_as("crew1@example.test"), "/status/", fetch_redirect_response=False
        )
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        self.assertIn("ADMINISTRATOR", access.target_roles)

    def test_an_identical_retry_returns_the_access_it_opened(self):
        operation_id = new_id()
        self.post_view_as("crew0@example.test", operation_id=operation_id)
        # A resubmitted form reaches the console while the access is open, so it is refused
        # and logged there (TEN-15, #417); the service still returns the access it opened.
        response = self.post_view_as("crew0@example.test", operation_id=operation_id)
        self.assertEqual(response.status_code, 403)
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        again = troubleshoot.open_access(
            administrator_id=str(self.admin.pk),
            agency_id=TEST_AGENCY_ID,
            scope_kind="VIEW_AS",
            scope_ids=[str(self.users[0].pk)],
            target_roles=["CREW"],
            reason=REASON,
            operation_id=operation_id,
        )
        self.assertEqual(again.pk, access.pk)
        self.assertEqual(TroubleshootAccess.objects.using(ROUTING_ALIAS).count(), 1)
        self.assertEqual(self.events(troubleshoot.OPENED, "DENIED"), [])

    def test_each_refusal_is_recorded_with_its_code_the_agency_and_the_reason_never_the_email(
        self,
    ):
        User.objects.create(
            organization=self.org,
            idp_issuer="https://accounts.google.com",
            idp_subject=f"subject-twin-{new_id()}",
            email="Twin@example.test",
            display_name="Twin A",
        )
        User.objects.create(
            organization=self.org,
            idp_issuer="https://accounts.google.com",
            idp_subject=f"subject-twin-{new_id()}",
            email="twin@example.test",
            display_name="Twin B",
        )
        agencies = Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID)
        current = agencies.values_list("applied_migrations", flat=True).get()
        cases = [
            ("nobody@example.test", "VIEW_AS_NO_MATCH", None, None),
            ("twin@example.test", "VIEW_AS_SEVERAL_MATCHES", None, None),
            ("gone@example.test", "VIEW_AS_TARGET_INACTIVE", None, None),
            ("crew1@example.test", "VIEW_AS_TARGET_HAS_NO_ROLES", None, None),
            ("crew0@example.test", "AGENCY_NOT_ACTIVE", {"state": Agency.SUSPENDED}, None),
            (
                "crew0@example.test",
                "AGENCY_NOT_CURRENT",
                {"applied_migrations": [["cya_accounts", "0001_initial"]], "schema_generation": 7},
                None,
            ),
            ("crew0@example.test", "TROUBLESHOOT_ACCESS_ALREADY_OPEN", None, "CONFIGURATION"),
        ]
        for email, code, change, already in cases:
            with self.subTest(code=code):
                if change:
                    agencies.update(**change)
                earlier = self.open(already) if already else None
                try:
                    self.assert_refused(email, code)
                finally:
                    agencies.update(
                        state=Agency.ACTIVE, applied_migrations=current, schema_generation=0
                    )
                    if earlier is not None:
                        troubleshoot.end_access(earlier.pk, administrator_id=str(self.admin.pk))
        self.assertEqual(len(self.events(troubleshoot.OPENED, "DENIED")), len(cases))

    def assert_refused(self, email, code):
        response = self.post_view_as(email)
        self.assertEqual(response.status_code, 409)
        if code.startswith("VIEW_AS") or code == "AGENCY_NOT_CURRENT":
            self.assertContains(response, "the attempt was recorded", status_code=409)
        event = self.events(troubleshoot.OPENED, "DENIED")[-1]
        self.assertEqual(event.reason_code, code)
        self.assertEqual(str(event.agency_id), TEST_AGENCY_ID)
        self.assertEqual(event.new_snapshot["reason"], REASON)
        self.assertEqual(event.new_snapshot["scope_kind"], "VIEW_AS")
        self.assertNotIn(email.split("@")[0], repr(event.new_snapshot).lower())
        outbox = RoutingAuditOutbox.objects.using(ROUTING_ALIAS).get(event=event)
        self.assertEqual(str(outbox.agency_id), TEST_AGENCY_ID)
        self.assertFalse(
            TroubleshootAccess.objects.using(ROUTING_ALIAS).filter(scope_kind="VIEW_AS").exists()
        )

    def test_a_malformed_form_or_unknown_agency_reads_and_records_nothing(self):
        before = self.writes()
        for fields in (
            {"email": "not-an-email"},
            {"reason": "short"},
            {"agency_id": new_id()},
            {"agency_id": "not-a-uuid"},
        ):
            with self.subTest(fields=fields):
                response = self.post_view_as(fields.pop("email", "crew0@example.test"), **fields)
                self.assertEqual(response.status_code, 409)
        self.assertEqual(self.writes(), before)

    def test_the_email_never_appears_in_an_address(self):
        response = self.post_view_as("crew0@example.test")
        self.assertNotIn("crew0", response["Location"])
        response = self.post_view_as("nobody@example.test")
        self.assertNotIn("nobody", response.get("Location", ""))


class ViewAsEndingTests(ViewAsCase):
    def test_the_administrator_ends_it_and_the_end_carries_the_request_count(self):
        access = self.open_view_as()
        troubleshoot.record_request(
            access.pk,
            administrator_id=str(self.admin.pk),
            route_name="home",
            path_ids=[],
            method="GET",
            outcome="SHOWN",
        )
        ended = troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        self.assertEqual(ended.end.how, "ENDED_BY_ADMINISTRATOR")
        (event,) = self.events(troubleshoot.ENDED)
        self.assertEqual(event.new_snapshot["requests"], 1)
        self.assertEqual(agency_audit_row(event)["new_snapshot"]["values"]["state"]["requests"], 1)

    def test_it_expires_after_four_hours_and_cannot_be_extended(self):
        opened = timezone.now() - timedelta(hours=5)
        access = self.open_view_as(now=opened)
        self.assertEqual(access.expires_at, opened + timedelta(hours=4))
        troubleshoot.close_expired()
        self.assertEqual(self.end_of(access).how, "EXPIRED")
        (event,) = self.events(troubleshoot.ENDED)
        self.assertEqual(event.new_snapshot["requests"], 0)
        self.assertIsNone(troubleshoot.check_view_as(access.pk, self.admin.pk))

    def test_signing_out_ends_view_as_and_scoped_pages(self):
        access = self.open_view_as()
        self.client.post("/system-admin/sign-out/")
        self.assertEqual(self.end_of(access).how, "SIGNED_OUT")
        other = make_admin()
        scoped = self.open("CONFIGURATION", administrator=other)
        troubleshoot.end_at_sign_out(other.pk)
        self.assertEqual(self.end_of(scoped).how, "SIGNED_OUT")

    def test_deactivating_the_administrator_ends_scoped_pages_too(self):
        other = make_admin()
        scoped = self.open("CONFIGURATION", administrator=other)
        admin_lifecycle.deactivate_system_administrator(
            other.pk, actor_id=self.admin.pk, operation_id=new_id()
        )
        self.assertEqual(self.end_of(scoped).how, "ADMIN_DEACTIVATED")

    def test_deactivating_the_administrator_ends_it_with_the_deactivator_as_actor(self):
        access = self.open_view_as()
        other = make_admin()
        admin_lifecycle.deactivate_system_administrator(
            self.admin.pk, actor_id=other.pk, operation_id=new_id()
        )
        self.assertEqual(self.end_of(access).how, "ADMIN_DEACTIVATED")
        (event,) = self.events(troubleshoot.ENDED)
        self.assertEqual(str(event.actor_id), str(other.pk))

    def test_the_next_check_ends_it_when_the_target_stops_qualifying(self):
        access = self.open_view_as()
        self.assertEqual(troubleshoot.check_view_as(access.pk, self.admin.pk).pk, access.pk)
        User.objects.filter(pk=self.users[0].pk).update(active=False)
        self.assertIsNone(troubleshoot.check_view_as(access.pk, self.admin.pk))
        self.assertEqual(self.end_of(access).how, "TARGET_INELIGIBLE")

    def test_the_next_check_ends_it_when_the_target_holds_no_role(self):
        access = self.open_view_as(user=self.users[1])
        self.assertIsNone(troubleshoot.check_view_as(access.pk, self.admin.pk))
        self.assertEqual(self.end_of(access).how, "TARGET_INELIGIBLE")

    def test_the_next_check_ends_it_when_the_agency_is_suspended(self):
        access = self.open_view_as()
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(state=Agency.SUSPENDED)
        self.assertIsNone(troubleshoot.check_view_as(access.pk, self.admin.pk))
        self.assertEqual(self.end_of(access).how, "AGENCY_INELIGIBLE")

    def test_an_agency_under_maintenance_fails_the_check_but_ends_nothing(self):
        access = self.open_view_as()
        Agency.objects.using(ROUTING_ALIAS).filter(pk=TEST_AGENCY_ID).update(maintenance=True)
        with self.assertRaises(read.AgencyUnavailable):
            troubleshoot.check_view_as(access.pk, self.admin.pk)
        self.assertIsNone(self.end_of(access))

    def test_the_check_refuses_another_id_another_form_or_another_administrator(self):
        access = self.open_view_as()
        self.assertIsNone(troubleshoot.check_view_as(new_id(), self.admin.pk))
        self.assertIsNone(troubleshoot.check_view_as(access.pk, make_admin().pk))
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        scoped = self.open("CONFIGURATION")
        self.assertIsNone(troubleshoot.check_view_as(scoped.pk, self.admin.pk))
        self.assertIsNone(self.end_of(scoped))

    def test_one_open_access_at_a_time(self):
        self.open_view_as()
        with self.assertRaisesMessage(
            troubleshoot.TroubleshootRefused, "troubleshoot_access_already_open"
        ):
            self.open_view_as()


class ViewAsRequestLogTests(ViewAsCase):
    def record(self, access, **fields):
        values = {
            "administrator_id": str(self.admin.pk),
            "route_name": "vehicle-detail",
            "path_ids": [str(self.vehicles[0].pk)],
            "method": "GET",
            "outcome": "SHOWN",
            **fields,
        }
        return troubleshoot.record_request(access.pk, **values)

    def test_a_request_records_only_its_route_ids_method_outcome_and_instant(self):
        access = self.open_view_as()
        row = self.record(access)
        stored = TroubleshootRequest.objects.using(ROUTING_ALIAS).values().get(pk=row.pk)
        self.assertEqual(
            set(stored),
            {"id", "access_id", "route_name", "path_ids", "method", "outcome", "requested_at"},
        )
        self.assertEqual(stored["path_ids"], [str(self.vehicles[0].pk)])

    def test_anything_but_those_shapes_is_refused(self):
        access = self.open_view_as()
        for fields in (
            {"route_name": "vehicles?q=crew0@example.test"},
            {"route_name": ""},
            {"path_ids": ["crew0@example.test"]},
            {"path_ids": ["a b"]},
            {"path_ids": [str(n) for n in range(11)]},
            {"method": "get"},
            {"outcome": "shown"},
            {"outcome": "OPENED"},
        ):
            with (
                self.subTest(fields=fields),
                self.assertRaisesMessage(
                    troubleshoot.TroubleshootRefused, "invalid_request_record"
                ),
            ):
                self.record(access, **fields)
        self.assertEqual(TroubleshootRequest.objects.using(ROUTING_ALIAS).count(), 0)

    def test_requests_are_refused_once_the_access_ended_or_for_another_access(self):
        scoped = self.open("CONFIGURATION")
        with self.assertRaisesMessage(
            troubleshoot.TroubleshootRefused, "troubleshoot_access_not_found"
        ):
            self.record(scoped)
        troubleshoot.end_access(scoped.pk, administrator_id=str(self.admin.pk))
        access = self.open_view_as()
        with self.assertRaisesMessage(
            troubleshoot.TroubleshootRefused, "troubleshoot_access_not_found"
        ):
            self.record(access, administrator_id=str(make_admin().pk))
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        with self.assertRaisesMessage(
            troubleshoot.TroubleshootRefused, "troubleshoot_access_ended"
        ):
            self.record(access)

    def test_the_table_is_append_only(self):
        access = self.open_view_as()
        row = self.record(access)
        for statement in (
            "UPDATE routing_troubleshoot_request SET method = 'POST'",
            "DELETE FROM routing_troubleshoot_request",
        ):
            with self.subTest(statement=statement), self.assertRaises(DatabaseError):
                with connections[ROUTING_ALIAS].cursor() as cursor:
                    cursor.execute(statement)
        self.assertTrue(TroubleshootRequest.objects.using(ROUTING_ALIAS).filter(pk=row.pk).exists())


@override_settings(**real_collaborator_settings())
class ViewAsAgencyListTests(RoutingAuditCleanup, TransactionTestCase):
    """The agency's Administration → System administrator access page, for view-as."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.harness = RoleHttpHarness()
        self.org = self.harness.org

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def test_administrators_see_the_form_target_reason_times_how_it_ended_and_requests(self):
        client, _administrator = self.harness.make_administrator("view-as-list-admin")
        _crew_client, target = self.harness.sign_in("view-as-list-crew")
        admin = make_admin()
        agency = Agency.objects.using(ROUTING_ALIAS).create(
            id=str(self.org.pk),
            name="Sample Agency",
            database_name=names.database_name(str(self.org.pk)),
        )
        access = troubleshoot.open_access(
            administrator_id=str(admin.pk),
            agency_id=str(agency.pk),
            scope_kind="VIEW_AS",
            scope_ids=[str(target.pk)],
            target_roles=["CREW"],
            reason=REASON,
            operation_id=new_id(),
        )
        for _ in range(2):
            troubleshoot.record_request(
                access.pk,
                administrator_id=str(admin.pk),
                route_name="home",
                path_ids=[],
                method="GET",
                outcome="SHOWN",
            )
        troubleshoot.end_at_sign_out(admin.pk)
        troubleshoot.refuse_open(
            administrator_id=str(admin.pk),
            agency_id=str(agency.pk),
            scope_kind="VIEW_AS",
            reason=REASON,
            operation_id=new_id(),
            named=["secret-person@example.test"],
            code="VIEW_AS_NO_MATCH",
        )
        for event in RoutingAuditEvent.objects.using(ROUTING_ALIAS).all():
            AuditEvent.objects.create(**agency_audit_row(event))
        page = client.get("/administration/system-administrator-access/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "View as a user", count=3)
        self.assertContains(page, target.email, count=2)
        self.assertContains(page, "roles CREW", count=2)
        self.assertContains(page, "The administrator signed out")
        self.assertContains(page, "2 requests")
        self.assertContains(page, "Viewing as a user refused: no user has the email entered")
        self.assertContains(page, REASON, count=3)
        self.assertNotContains(page, "secret-person")
