"""Agency-domain and host-relay configuration lifecycle (TEN-2, TEN-8; issue #367)."""

import json
from types import SimpleNamespace

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.test import RequestFactory, TransactionTestCase
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.routing import domains, domains_views
from cya.routing.admin_middleware import SystemAdministratorMiddleware
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    AgencyDomain,
    HostAlertRelayAgency,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    SystemAdministrator,
)
from cya.routing.tests import RoutingAuditCleanup


def make_agency(state=Agency.ACTIVE):
    agency_id = new_id()
    return Agency.objects.using(ROUTING_ALIAS).create(
        id=agency_id,
        name=f"Synthetic agency {agency_id[:8]}",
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


class StubTXTResolver:
    def __init__(self, value):
        self.value = value
        self.query = None

    def resolve(self, *args, **kwargs):
        self.query = (args, kwargs)
        if self.value is None:
            raise OSError("synthetic resolver failure")
        return [SimpleNamespace(strings=[self.value.encode("ascii")])]


class DomainServiceTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()

    def add(self, domain="ems.example.test", *, actor_id=None, **kwargs):
        return domains.add_domain(
            domain,
            agency_id=str(self.agency.pk),
            actor_id=actor_id or str(self.admin.pk),
            operation_id=new_id(),
            **kwargs,
        )

    def events(self, action=None):
        rows = RoutingAuditEvent.objects.using(ROUTING_ALIAS).order_by("recorded_at", "id")
        return list(rows.filter(action=action) if action else rows)

    def outboxes(self):
        return RoutingAuditOutbox.objects.using(ROUTING_ALIAS).order_by("created_at", "event_id")

    def test_domain_normalization_enforces_total_and_label_boundaries(self):
        domain_253 = ".".join(("a" * 63, "b" * 63, "c" * 63, "d" * 61))
        domain_254 = ".".join(("a" * 63, "b" * 63, "c" * 63, "d" * 62))
        self.assertEqual(len(domain_253), 253)
        self.assertEqual(domains.normalize_domain(domain_253), domain_253)
        with self.assertRaises(domains.DomainChangeRefused):
            domains.normalize_domain(domain_254)

        label_63 = f"{'a' * 63}.example.test"
        label_64 = f"{'a' * 64}.example.test"
        self.assertEqual(domains.normalize_domain(label_63), label_63)
        for value in (label_64, "-a.example.test", "a-.example.test", "a..b"):
            with self.subTest(value=value), self.assertRaises(domains.DomainChangeRefused):
                domains.normalize_domain(value)

    def test_domain_add_is_unverified_unique_and_audited_without_the_token(self):
        row = self.add()
        self.assertIsNone(row.verified_at)
        self.assertEqual(AgencyDomain.objects.using(ROUTING_ALIAS).count(), 1)
        (event,) = self.events("AGENCY_DOMAIN_ADDED")
        self.assertEqual(event.agency_id, str(self.agency.pk))
        self.assertEqual(event.new_snapshot["domain"], row.domain)
        self.assertNotIn(row.verification_token, json.dumps(event.new_snapshot))
        (outbox,) = self.outboxes()
        self.assertEqual((outbox.event_id, str(outbox.agency_id)), (event.pk, str(self.agency.pk)))

    def test_domain_add_refuses_invalid_or_already_owned_domains_without_an_event(self):
        for value in (
            "https://ems.example.test",
            "127.0.0.1",
            "bad_domain.example.test",
            "0." * 2000 + "example.test",
        ):
            with self.subTest(value=value), self.assertRaises(domains.DomainChangeRefused):
                self.add(value)
        row = self.add()
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            self.add(row.domain)
        self.assertEqual(caught.exception.args[0], "domain_already_owned")
        self.assertEqual(len(self.events()), 1)

    def test_domain_add_requires_active_agency_and_administrator(self):
        for state in (Agency.SUSPENDED, Agency.CLOSED):
            agency = make_agency(state)
            with self.subTest(state=state), self.assertRaises(domains.DomainChangeRefused):
                domains.add_domain(
                    "inactive.example.test",
                    agency_id=str(agency.pk),
                    actor_id=str(self.admin.pk),
                    operation_id=new_id(),
                )
        inactive = make_admin(active=False)
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            self.add("inactive-admin.example.test", actor_id=str(inactive.pk))
        self.assertEqual(caught.exception.args[0], "system_admin_actor_inactive")
        self.assertFalse(self.events())

    def test_verification_fails_closed_when_the_txt_value_is_wrong_or_dns_fails(self):
        row = self.add()
        for value in ("wrong-value", None):
            resolver = StubTXTResolver(value)
            with (
                self.subTest(value=value),
                self.assertRaises(domains.DomainChangeRefused) as caught,
            ):
                domains.verify_domain(
                    str(row.pk),
                    actor_id=str(self.admin.pk),
                    operation_id=new_id(),
                    resolver=resolver,
                )
            self.assertEqual(caught.exception.args[0], "verification_record_missing")
            self.assertEqual(resolver.query[0], ("_cya-verify.ems.example.test", "TXT"))
        row.refresh_from_db(using=ROUTING_ALIAS)
        self.assertIsNone(row.verified_at)
        self.assertEqual(len(self.events()), 1)

    def test_matching_txt_verifies_and_normalizes_case_and_trailing_dot_for_lookup(self):
        row = self.add()
        self.assertIsNone(domains.verified_agency_for_domain(row.domain))
        name, value = domains.txt_record(row)
        now = timezone.now()
        verified = domains.verify_domain(
            str(row.pk),
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            resolver=StubTXTResolver(value),
            now=now,
        )
        self.assertEqual(verified.verified_at, now)
        self.assertEqual(domains.verified_agency_for_domain("EMS.EXAMPLE.TEST."), self.agency)
        self.assertEqual(name, "_cya-verify.ems.example.test")
        self.assertEqual(len(self.events("AGENCY_DOMAIN_VERIFIED")), 1)
        self.assertEqual(self.outboxes().count(), 2)

    def test_removed_verified_domain_is_no_longer_resolvable(self):
        row = self.add()
        _, value = domains.txt_record(row)
        domains.verify_domain(
            str(row.pk),
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            resolver=StubTXTResolver(value),
        )
        self.assertEqual(domains.verified_agency_for_domain(row.domain), self.agency)
        domains.remove_domain(str(row.pk), actor_id=str(self.admin.pk), operation_id=new_id())
        self.assertIsNone(domains.verified_agency_for_domain(row.domain))

    def test_suspending_a_verified_domains_agency_stops_domain_resolution(self):
        row = self.add()
        _, value = domains.txt_record(row)
        domains.verify_domain(
            str(row.pk),
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
            resolver=StubTXTResolver(value),
        )
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(state=Agency.SUSPENDED)
        self.assertIsNone(domains.verified_agency_for_domain(row.domain))

    def test_verification_refuses_reuse_of_an_operation_id_for_a_different_change(self):
        row = self.add()
        other = make_agency()
        operation_id = new_id()
        domains.set_host_alert_relay_agency(
            str(other.pk), actor_id=str(self.admin.pk), operation_id=operation_id
        )
        _, value = domains.txt_record(row)
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            domains.verify_domain(
                str(row.pk),
                actor_id=str(self.admin.pk),
                operation_id=operation_id,
                resolver=StubTXTResolver(value),
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        row.refresh_from_db(using=ROUTING_ALIAS)
        self.assertIsNone(row.verified_at)

    def test_verification_checks_operation_id_conflicts_after_verification(self):
        row = self.add()
        other = make_agency()
        conflicting_operation_id = new_id()
        domains.set_host_alert_relay_agency(
            str(other.pk),
            actor_id=str(self.admin.pk),
            operation_id=conflicting_operation_id,
        )
        _, value = domains.txt_record(row)
        verification_operation_id = new_id()
        verified = domains.verify_domain(
            str(row.pk),
            actor_id=str(self.admin.pk),
            operation_id=verification_operation_id,
            resolver=StubTXTResolver(value),
        )
        self.assertEqual(
            domains.verify_domain(
                str(row.pk),
                actor_id=str(self.admin.pk),
                operation_id=verification_operation_id,
            ),
            verified,
        )
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            domains.verify_domain(
                str(row.pk),
                actor_id=str(self.admin.pk),
                operation_id=conflicting_operation_id,
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        self.assertEqual(len(self.events("AGENCY_DOMAIN_VERIFIED")), 1)

    def test_verification_refuses_a_domain_when_its_agency_is_not_active(self):
        row = self.add()
        name, value = domains.txt_record(row)
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(state=Agency.SUSPENDED)
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            domains.verify_domain(
                str(row.pk),
                actor_id=str(self.admin.pk),
                operation_id=new_id(),
                resolver=StubTXTResolver(value),
            )
        self.assertEqual(caught.exception.args[0], "agency_not_active")
        self.assertEqual(name, "_cya-verify.ems.example.test")
        self.assertEqual(len(self.events()), 1)

    def test_domain_removal_is_audited_and_identical_retry_is_idempotent(self):
        row = self.add()
        operation_id = new_id()
        domains.remove_domain(str(row.pk), actor_id=str(self.admin.pk), operation_id=operation_id)
        domains.remove_domain(str(row.pk), actor_id=str(self.admin.pk), operation_id=operation_id)
        self.assertFalse(AgencyDomain.objects.using(ROUTING_ALIAS).filter(pk=row.pk).exists())
        self.assertEqual(len(self.events("AGENCY_DOMAIN_REMOVED")), 1)
        self.assertEqual(self.outboxes().count(), 2)

    def test_relay_agency_changes_write_one_idempotent_audit_and_outbox(self):
        other = make_agency()
        operation_id = new_id()
        selected = domains.set_host_alert_relay_agency(
            str(self.agency.pk), actor_id=str(self.admin.pk), operation_id=operation_id
        )
        repeated = domains.set_host_alert_relay_agency(
            str(self.agency.pk), actor_id=str(self.admin.pk), operation_id=operation_id
        )
        self.assertEqual((selected.pk, selected.agency_id), (1, self.agency.pk))
        self.assertEqual(repeated.agency_id, self.agency.pk)
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            domains.set_host_alert_relay_agency(
                str(other.pk), actor_id=str(self.admin.pk), operation_id=operation_id
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        self.assertEqual(len(self.events("HOST_ALERT_RELAY_AGENCY_CHANGED")), 1)
        self.assertEqual(self.outboxes().count(), 1)

    def test_relay_agency_must_be_active(self):
        inactive = make_agency(Agency.SUSPENDED)
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            domains.set_host_alert_relay_agency(
                str(inactive.pk), actor_id=str(self.admin.pk), operation_id=new_id()
            )
        self.assertEqual(caught.exception.args[0], "agency_not_active")
        self.assertFalse(HostAlertRelayAgency.objects.using(ROUTING_ALIAS).exists())
        self.assertFalse(self.events())


class DomainConsoleViewTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.admin = make_admin()
        self.agency = make_agency()
        self.factory = RequestFactory()

    def request(self, path, data=None):
        if data is None:
            request = self.factory.get(path)
        else:
            request = self.factory.post(path, data)
        request.cya_system_admin = self.admin
        return request

    def test_console_displays_agencies_and_fixed_release_configuration(self):
        response = domains_views.home(self.request("/system-admin/agencies/"))
        body = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.agency.name, body)
        self.assertIn("Google Workspace is the only supported agency identity provider", body)
        self.assertIn("Vehicle checklist is always subscribed", body)

    def add_domain(self, name="ems.example.test"):
        response = domains_views.add(
            self.request(
                "/system-admin/agencies/domains/",
                {
                    "agency_id": str(self.agency.pk),
                    "domain": name,
                    "domain_id": new_id(),
                    "operation_id": new_id(),
                },
            )
        )
        self.assertEqual(response.status_code, 302)
        return response

    def test_each_console_page_has_one_heading(self):
        # #438: the shell prints the page title as the one <h1>; no page adds its own.
        from cya.routing import admin_views, tickets_views, troubleshoot_views

        pages = {
            "home": admin_views.home(self.request("/system-admin/")),
            "agencies": domains_views.home(self.request("/system-admin/agencies/")),
            "tickets": tickets_views.ticket_list(self.request("/system-admin/tickets/")),
            "troubleshooting": troubleshoot_views.home(self.request("/system-admin/troubleshoot/")),
        }
        for name, response in pages.items():
            with self.subTest(page=name):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content.decode().count("<h1"), 1)

    def test_an_unverified_domain_shows_its_txt_record_as_two_copyable_values(self):
        # #438 owner feedback: Name and Value on their own, with no punctuation to copy by mistake.
        location = self.add_domain()["Location"]
        self.assertEqual(location, "/system-admin/agencies/?saved=domain_added")
        row = AgencyDomain.objects.using(ROUTING_ALIAS).get(domain="ems.example.test")
        body = domains_views.home(self.request(location)).content.decode()
        self.assertIn(f'<code id="txt-name-{row.pk}">_cya-verify.ems.example.test</code>', body)
        self.assertIn(
            f'<code id="txt-value-{row.pk}">cya-verification={row.verification_token}</code>', body
        )
        self.assertIn("Domain added. Add its TXT record, then check it.", body)
        self.assertIn('data-copy="txt-value-', body)

    def test_saving_the_relay_organization_is_confirmed(self):
        # #438 owner feedback: the save was recorded but the page did not say so.
        response = domains_views.set_relay_agency(
            self.request(
                "/system-admin/agencies/host-relay/",
                {"agency_id": str(self.agency.pk), "operation_id": new_id()},
            )
        )
        self.assertEqual(response["Location"], "/system-admin/agencies/?saved=relay_saved")
        body = domains_views.home(self.request(response["Location"])).content.decode()
        self.assertIn("Host-alert relay organization saved.", body)
        self.assertIn('role="status"', body)
        self.assertIn(f"Current: <strong>{self.agency.name}</strong>", body)

    def test_an_unknown_confirmation_is_not_shown(self):
        body = domains_views.home(
            self.request("/system-admin/agencies/?saved=<script>")
        ).content.decode()
        self.assertNotIn("<script>alert", body)
        self.assertNotIn('class="save-state', body)

    def test_anonymous_console_requests_redirect_to_separate_admin_sign_in(self):
        request = self.factory.get("/system-admin/agencies/")
        request.session = SessionStore()
        response = SystemAdministratorMiddleware(domains_views.home)(request)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/system-admin/sign-in/")

    def test_console_domain_submission_creates_an_unverified_domain(self):
        response = domains_views.add(
            self.request(
                "/system-admin/agencies/domains/",
                {
                    "agency_id": str(self.agency.pk),
                    "domain": "ems.example.test",
                    "domain_id": new_id(),
                    "operation_id": new_id(),
                },
            )
        )
        self.assertEqual(response.status_code, 302)
        row = AgencyDomain.objects.using(ROUTING_ALIAS).get(domain="ems.example.test")
        self.assertIsNone(row.verified_at)
        self.assertEqual(RoutingAuditEvent.objects.using(ROUTING_ALIAS).count(), 1)
        self.assertEqual(RoutingAuditOutbox.objects.using(ROUTING_ALIAS).count(), 1)

    def test_verify_and_remove_unknown_domains_return_not_found_without_audit(self):
        domain_id = new_id()
        for view in (domains_views.verify, domains_views.remove):
            response = view(
                self.request(
                    f"/system-admin/agencies/domains/{domain_id}/",
                    {"operation_id": new_id()},
                ),
                domain_id,
            )
            self.assertEqual(response.status_code, 404)
        self.assertFalse(RoutingAuditEvent.objects.using(ROUTING_ALIAS).exists())
        self.assertFalse(RoutingAuditOutbox.objects.using(ROUTING_ALIAS).exists())
