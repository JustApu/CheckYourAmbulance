"""Troubleshooting access: open, end, expiry and their audit records (SPEC TEN-8, TEN-9; #369)."""

import io
import time
from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.management import call_command
from django.db import IntegrityError, OperationalError, connections, transaction
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from cya.accounts.fields import new_id, new_ordered_id
from cya.core.models import AuditEvent
from cya.routing import names, troubleshoot
from cya.routing.admin_middleware import SESSION_ADMIN_AUTH_TIME_KEY, SESSION_ADMIN_ID_KEY
from cya.routing.audit import RoutingActor, agency_audit_row, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    SystemAdministrator,
    TroubleshootAccess,
    TroubleshootEnd,
)
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

REASON = "Checklist publication fails for the night shift."


def make_agency(state=Agency.ACTIVE):
    agency_id = new_id()
    return Agency.objects.using(ROUTING_ALIAS).create(
        id=agency_id,
        name=f"Agency {agency_id[:8]}",
        state=state,
        database_name=f"cyaa{agency_id.replace('-', '')}",
    )


def make_admin(active=True):
    return SystemAdministrator.objects.using(ROUTING_ALIAS).create(
        id=new_id(),
        email=f"admin-{new_id()[:8]}@system.example.test",
        active=active,
        deactivated_at=None if active else timezone.now(),
    )


def events(action=None):
    rows = RoutingAuditEvent.objects.using(ROUTING_ALIAS).order_by("recorded_at", "id")
    return list(rows.filter(action=action) if action else rows)


class TroubleshootServiceTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()

    def open(self, **overrides):
        values = {
            "administrator_id": str(self.admin.pk),
            "agency_id": str(self.agency.pk),
            "scope_kind": TroubleshootAccess.CONFIGURATION,
            "scope_ids": [],
            "reason": REASON,
            "operation_id": new_id(),
        }
        values.update(overrides)
        return troubleshoot.open_access(**values)

    def assert_refused(self, code, **overrides):
        before = (len(events()), TroubleshootAccess.objects.using(ROUTING_ALIAS).count())
        with self.assertRaises(troubleshoot.TroubleshootRefused) as caught:
            self.open(**overrides)
        self.assertEqual(caught.exception.args[0], code)
        after = (len(events()), TroubleshootAccess.objects.using(ROUTING_ALIAS).count())
        self.assertEqual(after, before)

    def test_opening_records_an_agency_event_with_the_scope_and_reason(self):
        access = self.open()
        self.assertEqual(access.expires_at - access.opened_at, timedelta(hours=4))
        (event,) = events()
        self.assertEqual(event.action, troubleshoot.OPENED)
        self.assertEqual(event.actor_kind, RoutingAuditEvent.SYSTEM_ADMIN)
        self.assertEqual(event.actor_id, str(self.admin.pk))
        self.assertEqual((event.target_type, event.target_id), ("troubleshoot_access", access.pk))
        self.assertEqual(event.agency_id, str(self.agency.pk))
        self.assertEqual(event.new_snapshot["scope_kind"], "CONFIGURATION")
        self.assertEqual(event.new_snapshot["reason"], REASON)
        self.assertEqual(event.new_snapshot["administrator_email"], self.admin.email)
        # The outbox copies it to the agency's own audit log (#368).
        outbox = RoutingAuditOutbox.objects.using(ROUTING_ALIAS).get()
        self.assertEqual((outbox.event_id, str(outbox.agency_id)), (event.id, str(self.agency.pk)))
        row = agency_audit_row(event)
        self.assertEqual(row["target_type"], "ORGANIZATION")
        self.assertEqual(row["new_snapshot"]["values"]["state"]["reason"], REASON)

    def test_vehicle_and_user_scopes_are_stored_sorted_and_checked(self):
        vehicles = sorted(new_id() for _ in range(3))
        access = self.open(scope_kind="VEHICLES", scope_ids=list(reversed(vehicles)))
        self.assertEqual(access.scope_ids, vehicles)
        troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        user_id = new_id()
        self.assertEqual(self.open(scope_kind="USER", scope_ids=[user_id]).scope_ids, [user_id])

    def test_a_malformed_scope_or_reason_is_refused_and_writes_nothing(self):
        cases = [
            ("invalid_scope_kind", {"scope_kind": "EVERYTHING"}),
            ("invalid_scope_ids", {"scope_ids": [new_id()]}),  # configuration takes none
            ("invalid_scope_ids", {"scope_kind": "USER", "scope_ids": []}),
            ("invalid_scope_ids", {"scope_kind": "USER", "scope_ids": [new_id(), new_id()]}),
            ("invalid_scope_ids", {"scope_kind": "VEHICLES", "scope_ids": []}),
            (
                "invalid_scope_ids",
                {"scope_kind": "VEHICLES", "scope_ids": [new_id() for _ in range(11)]},
            ),
            ("invalid_scope_ids", {"scope_kind": "VEHICLES", "scope_ids": ["not-a-uuid"]}),
            ("invalid_scope_ids", {"scope_kind": "VEHICLES", "scope_ids": ["A" * 36]}),
            ("invalid_reason", {"reason": "short"}),
            ("invalid_reason", {"reason": "x" * 501}),
            ("invalid_reason", {"reason": None}),
        ]
        same = new_id()
        cases.append(("invalid_scope_ids", {"scope_kind": "VEHICLES", "scope_ids": [same, same]}))
        for code, overrides in cases:
            with self.subTest(code=code, overrides=overrides):
                self.assert_refused(code, **overrides)

    def test_only_an_active_agency_and_an_active_administrator(self):
        self.assert_refused("agency_not_found", agency_id=new_id())
        self.assert_refused("agency_not_active", agency_id=str(make_agency(Agency.SUSPENDED).pk))
        self.assert_refused("agency_not_active", agency_id=str(make_agency(Agency.CLOSED).pk))
        inactive = make_admin(active=False)
        self.assert_refused("system_admin_actor_inactive", administrator_id=str(inactive.pk))
        self.assert_refused("system_admin_actor_inactive", administrator_id=new_id())

    def test_one_open_access_per_administrator(self):
        self.open()
        self.assert_refused("troubleshoot_access_already_open")
        # Another administrator is not blocked.
        other = make_admin()
        self.open(administrator_id=str(other.pk))

    def test_an_identical_retry_returns_the_same_access_and_a_changed_one_is_refused(self):
        operation_id = new_id()
        first = self.open(operation_id=operation_id)
        again = self.open(operation_id=operation_id)
        self.assertEqual(again.pk, first.pk)
        self.assertEqual(len(events()), 1)
        self.assert_refused(
            "operation_id_conflict", operation_id=operation_id, reason=REASON + " (changed)"
        )

    def test_ending_records_the_end_once_and_frees_the_administrator(self):
        access = self.open()
        ended = troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        self.assertTrue(ended.recorded_now)
        self.assertEqual(ended.end.how, TroubleshootEnd.ENDED_BY_ADMINISTRATOR)
        again = troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        self.assertFalse(again.recorded_now)
        (event,) = events(troubleshoot.ENDED)
        self.assertEqual(event.operation_id, troubleshoot.end_operation_id(access.pk))
        self.assertEqual(event.actor_id, str(self.admin.pk))
        self.assertEqual(event.new_snapshot["how"], "ENDED_BY_ADMINISTRATOR")
        self.assertEqual(event.prior_snapshot["reason"], REASON)
        self.assertEqual(event.agency_id, str(self.agency.pk))
        self.assertIsNone(troubleshoot.current_access(str(self.admin.pk)))
        self.open()

    def test_only_the_opener_may_end_it(self):
        access = self.open()
        other = make_admin()
        with self.assertRaises(troubleshoot.TroubleshootRefused) as caught:
            troubleshoot.end_access(access.pk, administrator_id=str(other.pk))
        self.assertEqual(caught.exception.args[0], "troubleshoot_access_not_found")
        self.assertEqual(events(troubleshoot.ENDED), [])

    def test_expiry_is_recorded_once_by_whichever_path_finds_it(self):
        start = timezone.now() - timedelta(hours=5)
        access = self.open(now=start)
        self.assertIsNone(troubleshoot.current_access(str(self.admin.pk)))
        (event,) = events(troubleshoot.ENDED)
        self.assertEqual(event.actor_kind, RoutingAuditEvent.OPERATOR)
        self.assertEqual(event.new_snapshot["how"], "EXPIRED")
        self.assertEqual(event.new_snapshot["ended_at"], access.expires_at.isoformat())
        out = io.StringIO()
        call_command("close_troubleshooting_access", stdout=out)
        self.assertIn("closed=0", out.getvalue())
        # Ending it by hand afterwards returns the recorded expiry.
        late = troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        self.assertEqual((late.end.how, late.recorded_now), ("EXPIRED", False))
        self.assertEqual(len(events(troubleshoot.ENDED)), 1)

    def test_an_end_after_expiry_is_recorded_as_expired(self):
        access = self.open(now=timezone.now() - timedelta(hours=4, seconds=1))
        ended = troubleshoot.end_access(access.pk, administrator_id=str(self.admin.pk))
        self.assertEqual(ended.end.how, TroubleshootEnd.EXPIRED)
        self.assertEqual(ended.end.ended_at, access.expires_at)

    def test_an_expired_access_does_not_block_opening_and_its_end_is_recorded_first(self):
        expired = self.open(now=timezone.now() - timedelta(hours=5))
        self.open()
        self.assertTrue(
            TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=expired.pk).exists()
        )

    def test_the_command_closes_expired_access_and_its_dry_run_writes_nothing(self):
        expired = self.open(now=timezone.now() - timedelta(hours=5))
        other = make_admin()
        live = self.open(administrator_id=str(other.pk))
        out = io.StringIO()
        call_command("close_troubleshooting_access", "--dry-run", stdout=out)
        self.assertIn("expired=1", out.getvalue())
        self.assertIn(str(expired.pk), out.getvalue())
        self.assertEqual(events(troubleshoot.ENDED), [])
        out = io.StringIO()
        call_command("close_troubleshooting_access", stdout=out)
        self.assertEqual(out.getvalue().strip(), "closed=1 already_ended=0")
        call_command("close_troubleshooting_access", stdout=io.StringIO())
        (event,) = events(troubleshoot.ENDED)
        self.assertEqual(event.target_id, expired.pk)
        self.assertEqual(troubleshoot.current_access(str(other.pk)).pk, live.pk)

    def test_a_deactivated_administrators_access_still_expires(self):
        access = self.open(now=timezone.now() - timedelta(hours=5))
        SystemAdministrator.objects.using(ROUTING_ALIAS).filter(pk=self.admin.pk).update(
            active=False, deactivated_at=timezone.now()
        )
        call_command("close_troubleshooting_access", stdout=io.StringIO())
        self.assertTrue(
            TroubleshootEnd.objects.using(ROUTING_ALIAS).filter(access_id=access.pk).exists()
        )


class TroubleshootSchemaTests(RoutingAuditCleanup, TransactionTestCase):
    """The database refuses what the service would never write (migration cya_routing 0008)."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()

    def insert(self, **overrides):
        now = timezone.now()
        values = {
            "id": new_ordered_id(),
            "administrator_id": str(self.admin.pk),
            "agency_id": str(self.agency.pk),
            "scope_kind": "CONFIGURATION",
            "scope_ids": [],
            "reason": REASON,
            "opened_at": now,
            "expires_at": now + timedelta(hours=4),
            "operation_id": new_id(),
        }
        values.update(overrides)
        with transaction.atomic(using=ROUTING_ALIAS):
            return TroubleshootAccess.objects.using(ROUTING_ALIAS).create(**values)

    def test_checks_refuse_bad_rows(self):
        now = timezone.now()
        bad = [
            {"expires_at": now + timedelta(hours=4, seconds=1), "opened_at": now},
            {"expires_at": now, "opened_at": now},
            {"reason": "short"},
            {"scope_kind": "EVERYTHING"},
            {"scope_ids": [new_id()]},
            {"scope_kind": "USER", "scope_ids": []},
            {"scope_kind": "VEHICLES", "scope_ids": []},
            {"scope_kind": "VEHICLES", "scope_ids": [new_id() for _ in range(11)]},
            {"scope_kind": "VEHICLES", "scope_ids": {"id": new_id()}},
            {"operation_id": new_id().upper()},
        ]
        for overrides in bad:
            with self.subTest(overrides=overrides), self.assertRaises(IntegrityError):
                self.insert(**overrides)
        self.insert(scope_kind="VEHICLES", scope_ids=[new_id() for _ in range(10)])

    def test_rows_are_append_only(self):
        access = self.insert()
        TroubleshootEnd.objects.using(ROUTING_ALIAS).create(
            id=new_ordered_id(), access=access, ended_at=timezone.now(), how="EXPIRED"
        )
        for statement in (
            "UPDATE routing_troubleshoot_access SET reason = reason",
            "DELETE FROM routing_troubleshoot_access",
            "UPDATE routing_troubleshoot_end SET how = how",
            "DELETE FROM routing_troubleshoot_end",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(OperationalError), connections[ROUTING_ALIAS].cursor() as c:
                    c.execute(statement)
        with self.assertRaises(IntegrityError), transaction.atomic(using=ROUTING_ALIAS):
            TroubleshootEnd.objects.using(ROUTING_ALIAS).create(
                id=new_ordered_id(), access=access, ended_at=timezone.now(), how="SOMEHOW"
            )


def admin_client(administrator):
    store = SessionStore()
    store[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
    store[SESSION_ADMIN_AUTH_TIME_KEY] = int(time.time())
    store.save()
    client = Client()
    client.cookies[settings.SESSION_COOKIE_NAME] = store.session_key
    return client


class TroubleshootAdminPageTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()
        self.client = admin_client(self.admin)

    def test_open_then_end_through_the_pages(self):
        page = self.client.get("/system-admin/troubleshoot/")
        self.assertContains(page, self.agency.name)
        self.assertContains(page, "Do not enter patient information.")
        self.assertContains(self.client.get("/system-admin/"), "/system-admin/troubleshoot/")
        response = self.client.post(
            "/system-admin/troubleshoot/open/",
            {
                "operation_id": new_id(),
                "agency_id": str(self.agency.pk),
                "scope_kind": "CONFIGURATION",
                "reason": REASON,
            },
        )
        self.assertRedirects(response, "/system-admin/troubleshoot/", fetch_redirect_response=False)
        access = TroubleshootAccess.objects.using(ROUTING_ALIAS).get()
        page = self.client.get("/system-admin/troubleshoot/")
        self.assertContains(page, "Your open access")
        self.assertContains(page, f"/system-admin/troubleshoot/{access.pk}/end/")
        response = self.client.post(f"/system-admin/troubleshoot/{access.pk}/end/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(events(troubleshoot.ENDED)), 1)

    def test_refusals_answer_without_writing(self):
        response = self.client.post(
            "/system-admin/troubleshoot/open/",
            {
                "operation_id": new_id(),
                "agency_id": str(self.agency.pk),
                "scope_kind": "CONFIGURATION",
                "reason": "short",
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Give a reason", status_code=409)
        response = self.client.post(
            "/system-admin/troubleshoot/open/",
            {"operation_id": "x", "agency_id": str(self.agency.pk), "reason": REASON},
        )
        self.assertEqual(response.status_code, 400)
        other = make_admin()
        theirs = troubleshoot.open_access(
            administrator_id=str(other.pk),
            agency_id=str(self.agency.pk),
            scope_kind="CONFIGURATION",
            scope_ids=[],
            reason=REASON,
            operation_id=new_id(),
        )
        response = self.client.post(f"/system-admin/troubleshoot/{theirs.pk}/end/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.post("/system-admin/troubleshoot/nope/end/").status_code, 404)
        self.assertEqual(len(events()), 1)
        self.assertEqual(self.client.get("/system-admin/troubleshoot/open/").status_code, 405)

    def test_signed_out_is_sent_to_sign_in(self):
        response = Client().get("/system-admin/troubleshoot/")
        self.assertIn(response.status_code, (302, 303))
        self.assertIn("/system-admin/sign-in/", response["Location"])


@override_settings(**real_collaborator_settings())
class SystemAdministratorAccessPageTests(RoutingAuditCleanup, TransactionTestCase):
    """The agency's Administration → System administrator access page."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.harness = RoleHttpHarness()
        self.org = self.harness.org

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def delivered(self, *, administrator_email, reason):
        """Write the agency copies the routing audit delivery would write (#368)."""
        admin = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            id=new_id(), email=administrator_email
        )
        agency = Agency.objects.using(ROUTING_ALIAS).create(
            id=str(self.org.pk),
            name="Sample Agency",
            database_name=names.database_name(str(self.org.pk)),
        )
        access = troubleshoot.open_access(
            administrator_id=str(admin.pk),
            agency_id=str(agency.pk),
            scope_kind="VEHICLES",
            scope_ids=[new_id(), new_id()],
            reason=reason,
            operation_id=new_id(),
        )
        troubleshoot.end_access(access.pk, administrator_id=str(admin.pk))
        for event in events():
            AuditEvent.objects.create(**agency_audit_row(event))

    def test_an_administrator_sees_opened_and_ended_access(self):
        self.delivered(administrator_email="helper@system.example.test", reason=REASON)
        client, _user = self.harness.make_administrator("admin-access-log")
        landing = client.get("/administration/")
        self.assertContains(landing, "/administration/system-administrator-access/")
        page = client.get("/administration/system-administrator-access/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "helper@system.example.test", count=2)
        self.assertContains(page, REASON, count=2)
        self.assertContains(page, "Named vehicles (2)", count=2)
        self.assertContains(page, "Ended by the administrator")
        self.assertContains(page, "Showing 1 to 2 of 2.")

    def test_an_administrator_added_by_a_system_administrator_is_listed(self):
        # Issue #453: the agency's copy of AGENCY_ADMINISTRATOR_RECOVERED, as the delivery writes it.
        admin = SystemAdministrator.objects.using(ROUTING_ALIAS).create(
            id=new_id(), email="helper@system.example.test"
        )
        Agency.objects.using(ROUTING_ALIAS).create(
            id=str(self.org.pk),
            name="Sample Agency",
            database_name=names.database_name(str(self.org.pk)),
        )
        client, user = self.harness.make_administrator("admin-recovered")
        reason = "Both Administrators left the agency."
        for actor, extra in (
            (RoutingActor.system_admin(str(admin.pk)), {"administrator_email": admin.email}),
            (
                RoutingActor.operator("recover_agency_administrator by operator1"),
                {"administrator_email": None, "repaired_by": "x", "repair_reason": "lost"},
            ),
        ):
            with transaction.atomic(using=ROUTING_ALIAS):
                record_change(
                    operation_id=new_id(),
                    actor=actor,
                    action="AGENCY_ADMINISTRATOR_RECOVERED",
                    target=("agency_user", str(user.pk)),
                    prior=None,
                    new={
                        "user_id": str(user.pk),
                        "created": actor.kind == "SYSTEM_ADMIN",
                        "role": "ADMINISTRATOR",
                        "reason": reason,
                        **extra,
                    },
                    agency=str(self.org.pk),
                )
        for event in events():
            AuditEvent.objects.create(**agency_audit_row(event))
        page = client.get("/administration/system-administrator-access/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Administrator added, new account", count=1)
        self.assertContains(page, "Administrator added (record restored later)", count=1)
        self.assertContains(page, "helper@system.example.test", count=1)
        self.assertContains(page, "The server operator", count=1)
        self.assertNotContains(page, "operator1")
        self.assertContains(page, reason, count=2)
        self.assertContains(page, user.email, count=2)
        self.assertNotContains(page, str(user.pk))

    def test_an_empty_log_says_so(self):
        client, _user = self.harness.make_administrator("admin-access-empty")
        page = client.get("/administration/system-administrator-access/")
        self.assertContains(
            page,
            "No system administrator has opened access to your agency or added an Administrator to it.",
        )

    def test_other_roles_are_refused_and_the_refusal_is_audited(self):
        client, user = self.harness.sign_in("crew-access-log")
        before = AuditEvent.objects.filter(actor_user_id=user.pk).count()
        response = client.get("/administration/system-administrator-access/")
        self.assertEqual(response.status_code, 403)
        self.assertGreater(AuditEvent.objects.filter(actor_user_id=user.pk).count(), before)
