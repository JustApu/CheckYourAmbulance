"""Agency-domain configuration lifecycle (TEN-2, TEN-8; issue #367)."""

import json
from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.management import CommandError, call_command
from django.db import OperationalError
from django.test import RequestFactory, TransactionTestCase
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.routing import domains, domains_views
from cya.routing.admin_middleware import SystemAdministratorMiddleware
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    AgencyDomain,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    SystemAdministrator,
)
from cya.routing.tests import RoutingAuditCleanup
from cya.routing.troubleshoot_read import AgencyUnavailable


def make_agency(state=Agency.ACTIVE, station_zone=""):
    agency_id = new_id()
    return Agency.objects.using(ROUTING_ALIAS).create(
        id=agency_id,
        name=f"Synthetic agency {agency_id[:8]}",
        state=state,
        database_name=f"cyaa{agency_id.replace('-', '')}",
        station_zone=station_zone,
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
        domains.add_domain(
            "other.example.test",
            agency_id=str(other.pk),
            actor_id=str(self.admin.pk),
            operation_id=operation_id,
            domain_id=new_id(),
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
        domains.add_domain(
            "other.example.test",
            agency_id=str(other.pk),
            actor_id=str(self.admin.pk),
            operation_id=conflicting_operation_id,
            domain_id=new_id(),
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

    def test_removing_a_closed_agencys_domain_frees_it_for_another_agency(self):
        # TEN-14, amendment 14.2.0 (#480): a domain a closed agency held can be given to another.
        row = self.add()
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(state=Agency.CLOSED)
        other = make_agency()
        with self.assertRaises(domains.DomainChangeRefused) as caught:
            domains.add_domain(
                "ems.example.test",
                agency_id=str(other.pk),
                actor_id=str(self.admin.pk),
                operation_id=new_id(),
            )
        self.assertEqual(caught.exception.args[0], "domain_already_owned")
        domains.remove_domain(str(row.pk), actor_id=str(self.admin.pk), operation_id=new_id())
        self.assertFalse(AgencyDomain.objects.using(ROUTING_ALIAS).filter(pk=row.pk).exists())
        (removed,) = self.events("AGENCY_DOMAIN_REMOVED")
        self.assertEqual(str(removed.agency_id), str(self.agency.pk))
        self.assertEqual(removed.new_snapshot["domain"], "ems.example.test")
        freed = domains.add_domain(
            "ems.example.test",
            agency_id=str(other.pk),
            actor_id=str(self.admin.pk),
            operation_id=new_id(),
        )
        self.assertEqual(freed.agency_id, other.pk)
        self.assertIsNone(freed.verified_at)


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
                f"/system-admin/agencies/{self.agency.pk}/domains/",
                {
                    "domain": name,
                    "domain_id": new_id(),
                    "operation_id": new_id(),
                },
            ),
            str(self.agency.pk),
        )
        self.assertEqual(response.status_code, 302)
        return response

    def test_each_console_page_has_one_heading(self):
        # #438: the shell prints the page title as the one <h1>; no page adds its own.
        from cya.routing import admin_views, tickets_views, troubleshoot_views

        pages = {
            "home": admin_views.home(self.request("/system-admin/")),
            "agencies": domains_views.home(self.request("/system-admin/agencies/")),
            "agency": domains_views.agency(
                self.request(f"/system-admin/agencies/{self.agency.pk}/"), str(self.agency.pk)
            ),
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
        self.assertEqual(location, f"/system-admin/agencies/{self.agency.pk}/?saved=domain_added")
        row = AgencyDomain.objects.using(ROUTING_ALIAS).get(domain="ems.example.test")
        response = domains_views.agency(self.request(location), str(self.agency.pk))
        body = response.content.decode()
        self.assertIn(f'<code id="txt-name-{row.pk}">_cya-verify.ems.example.test</code>', body)
        self.assertIn(
            f'<code id="txt-value-{row.pk}">cya-verification={row.verification_token}</code>', body
        )
        self.assertIn("Domain added. Add its TXT record, then check it.", body)
        self.assertIn('data-copy="txt-value-', body)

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
                f"/system-admin/agencies/{self.agency.pk}/domains/",
                {
                    "domain": "ems.example.test",
                    "domain_id": new_id(),
                    "operation_id": new_id(),
                },
            ),
            str(self.agency.pk),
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

    def agency_page(self, agency, query=""):
        path = f"/system-admin/agencies/{agency.pk}/{query}"
        return domains_views.agency(self.request(path), str(agency.pk))

    def test_the_agencies_page_has_one_row_per_agency_and_no_forms(self):
        # #468: one row per agency, linking its own page; the changes are made there.
        self.add_domain()
        closed = make_agency(Agency.CLOSED)
        body = domains_views.home(self.request("/system-admin/agencies/")).content.decode()
        self.assertIn(f'<a href="/system-admin/agencies/{self.agency.pk}/">', body)
        self.assertIn(f'<a href="/system-admin/agencies/{closed.pk}/">', body)
        self.assertIn("0 of 1 verified", body)
        self.assertIn("Closed", body)
        self.assertNotIn('method="post"', body)
        self.assertNotIn("ems.example.test", body)

    def test_an_active_agency_page_holds_its_domains_and_actions(self):
        self.add_domain()
        body = self.agency_page(self.agency).content.decode()
        self.assertIn("ems.example.test", body)
        self.assertIn(f'action="/system-admin/agencies/{self.agency.pk}/domains/"', body)
        self.assertNotIn('name="agency_id"', body)
        self.assertIn(f"/system-admin/agencies/{self.agency.pk}/recover-administrator/", body)
        self.assertIn(f'href="/system-admin/troubleshoot/?agency={self.agency.pk}"', body)
        self.assertIn(f"/system-admin/agencies/{self.agency.pk}/offboarding/start/", body)

    def test_a_closed_agency_page_offers_only_removing_a_domain(self):
        closed = make_agency(Agency.CLOSED)
        AgencyDomain.objects.using(ROUTING_ALIAS).create(
            id=new_id(), agency=closed, domain="closed.example.test", verification_token="x" * 32
        )
        response = self.agency_page(closed)
        body = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("closed.example.test", body)
        self.assertIn("This agency is closed.", body)
        # TEN-14, amendment 14.2.0 (#480): the one change a closed agency's page offers.
        self.assertEqual(body.count('method="post"'), 1)
        self.assertIn("/system-admin/agencies/domains/", body)
        self.assertIn('aria-label="Remove closed.example.test"', body)
        self.assertNotIn("troubleshoot", body)
        self.assertNotIn("recover-administrator", body)

    def test_an_active_agency_page_shows_its_time_zone_read_only(self):
        # TIME-5 (#477): set at agency setup, read from the agency's own database, never editable here.
        Organization.objects.create(
            id=self.agency.pk, name=self.agency.name, station_zone="America/Chicago"
        )
        with mock.patch.object(
            domains_views, "agency_reader", return_value=nullcontext()
        ) as reader:
            body = self.agency_page(self.agency).content.decode()
        reader.assert_called_once_with(str(self.agency.pk))
        self.assertIn('<p id="agency-time-zone-value"><code>America/Chicago</code></p>', body)
        self.assertIn("Set at agency setup.", body)
        self.assertNotIn('name="time_zone"', body)
        self.assertNotIn('name="station_zone"', body)

    def test_an_unreadable_time_zone_does_not_stop_the_agency_page(self):
        with mock.patch.object(
            domains_views, "agency_reader", side_effect=AgencyUnavailable("agency_upgrading")
        ):
            response = self.agency_page(self.agency)
        body = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("The time zone can't be read right now.", body)
        self.assertIn(f"/system-admin/agencies/{self.agency.pk}/offboarding/start/", body)

    def test_a_closed_agency_page_does_not_read_its_database_for_the_time_zone(self):
        closed = make_agency(Agency.CLOSED)
        with mock.patch.object(domains_views, "agency_reader") as reader:
            body = self.agency_page(closed).content.decode()
        reader.assert_not_called()
        self.assertIn("Not recorded for this agency.", body)

    def test_the_recorded_zone_is_shown_in_every_state_without_reading_the_agency(self):
        # TIME-5 (#484): the routing entry carries the zone, so an offboarding agency's page shows
        # the zone its Administrators still see, and a closed one shows the zone it had.
        for state in (Agency.ACTIVE, Agency.SUSPENDED, Agency.OFFBOARDING, Agency.CLOSED):
            with self.subTest(state=state):
                agency = make_agency(state, station_zone="America/Denver")
                with mock.patch.object(domains_views, "agency_reader") as reader:
                    body = self.agency_page(agency).content.decode()
                reader.assert_not_called()
                self.assertIn(
                    '<p id="agency-time-zone-value"><code>America/Denver</code></p>', body
                )

    def test_an_unrecorded_zone_of_a_suspended_or_offboarding_agency_is_not_read(self):
        for state in (Agency.SUSPENDED, Agency.OFFBOARDING):
            with self.subTest(state=state):
                agency = make_agency(state)
                with mock.patch.object(domains_views, "agency_reader") as reader:
                    response = self.agency_page(agency)
                reader.assert_not_called()
                self.assertEqual(response.status_code, 200)
                self.assertIn("Not recorded for this agency.", response.content.decode())

    def test_a_database_error_reading_the_zone_does_not_stop_the_agency_page(self):
        # For example a lock-wait timeout during a migration fence (#484).
        with (
            mock.patch.object(domains_views, "agency_reader", return_value=nullcontext()),
            mock.patch.object(
                Organization.objects,
                "filter",
                side_effect=OperationalError(1205, "Lock wait timeout exceeded"),
            ),
            self.assertLogs("cya.routing.admin_views", "ERROR") as logs,
        ):
            response = self.agency_page(self.agency)
        self.assertEqual(response.status_code, 200)
        self.assertIn("The time zone can't be read right now.", response.content.decode())
        self.assertIn("agency time zone unavailable (OperationalError)", logs.output[0])
        self.assertNotIn("Lock wait", logs.output[0])

    def test_the_recorded_zone_is_read_with_the_agency_not_by_a_later_query(self):
        # A deferred-field load would be a second routing query outside the page's DatabaseError
        # handling (Codex, PR #490); make any such load fail, and the page must still render.
        agency = make_agency(station_zone="America/Denver")
        with mock.patch.object(
            Agency, "refresh_from_db", side_effect=OperationalError(2013, "Lost connection")
        ):
            response = self.agency_page(agency)
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            '<p id="agency-time-zone-value"><code>America/Denver</code></p>',
            response.content.decode(),
        )

    def test_a_routing_failure_reading_the_agency_shows_the_unavailable_page(self):
        with (
            mock.patch.object(
                Agency.objects,
                "using",
                side_effect=OperationalError(2013, "Lost connection"),
            ),
            self.assertLogs("cya.routing.admin_views", "ERROR"),
        ):
            response = self.agency_page(self.agency)
        self.assertEqual(response.status_code, 503)

    def test_the_page_offers_no_way_to_change_the_recorded_zone(self):
        agency = make_agency(station_zone="America/Denver")
        body = self.agency_page(agency).content.decode()
        self.assertNotIn('name="station_zone"', body)
        self.assertNotIn('name="time_zone"', body)

    def test_an_unknown_agency_page_is_not_found(self):
        for agency_id in (new_id(), "not-a-uuid"):
            with self.subTest(agency_id=agency_id):
                path = f"/system-admin/agencies/{agency_id}/"
                response = domains_views.agency(self.request(path), agency_id)
                self.assertEqual(response.status_code, 404)
                self.assertIn("That agency was not found.", response.content.decode())

    def test_a_domain_cannot_be_added_to_a_suspended_agency(self):
        suspended = make_agency(Agency.SUSPENDED)
        body = self.agency_page(suspended).content.decode()
        self.assertNotIn(f'action="/system-admin/agencies/{suspended.pk}/domains/"', body)
        response = domains_views.add(
            self.request(
                f"/system-admin/agencies/{suspended.pk}/domains/",
                {"domain": "late.example.test", "domain_id": new_id(), "operation_id": new_id()},
            ),
            str(suspended.pk),
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("Domains can only be added to an active agency.", response.content.decode())
        self.assertFalse(AgencyDomain.objects.using(ROUTING_ALIAS).exists())

    def test_removing_a_domain_returns_to_its_agency_page(self):
        self.add_domain()
        row = AgencyDomain.objects.using(ROUTING_ALIAS).get(domain="ems.example.test")
        response = domains_views.remove(
            self.request(
                f"/system-admin/agencies/domains/{row.pk}/remove/", {"operation_id": new_id()}
            ),
            str(row.pk),
        )
        self.assertEqual(
            response["Location"], f"/system-admin/agencies/{self.agency.pk}/?saved=domain_removed"
        )

    def test_a_replayed_removal_returns_to_the_agency_list(self):
        self.add_domain()
        row = AgencyDomain.objects.using(ROUTING_ALIAS).get(domain="ems.example.test")
        operation_id = new_id()
        path = f"/system-admin/agencies/domains/{row.pk}/remove/"
        first = domains_views.remove(
            self.request(path, {"operation_id": operation_id}), str(row.pk)
        )
        again = domains_views.remove(
            self.request(path, {"operation_id": operation_id}), str(row.pk)
        )
        self.assertEqual(
            first["Location"], f"/system-admin/agencies/{self.agency.pk}/?saved=domain_removed"
        )
        self.assertEqual(again["Location"], "/system-admin/agencies/?saved=domain_removed")

    def test_removing_a_closed_agencys_domain_returns_to_its_page(self):
        self.add_domain()
        row = AgencyDomain.objects.using(ROUTING_ALIAS).get(domain="ems.example.test")
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(state=Agency.CLOSED)
        response = domains_views.remove(
            self.request(
                f"/system-admin/agencies/domains/{row.pk}/remove/", {"operation_id": new_id()}
            ),
            str(row.pk),
        )
        self.assertEqual(
            response["Location"], f"/system-admin/agencies/{self.agency.pk}/?saved=domain_removed"
        )
        self.assertFalse(AgencyDomain.objects.using(ROUTING_ALIAS).filter(pk=row.pk).exists())
        self.assertTrue(
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(action="AGENCY_DOMAIN_REMOVED")
            .exists()
        )

    def test_verifying_a_domain_returns_to_its_own_agency_page(self):
        self.add_domain()
        row = AgencyDomain.objects.using(ROUTING_ALIAS).get(domain="ems.example.test")
        other = make_agency()
        path = f"/system-admin/agencies/domains/{row.pk}/verify/"
        with mock.patch.object(domains, "verify_domain") as verify:
            response = domains_views.verify(
                self.request(path, {"operation_id": new_id()}), str(row.pk)
            )
        verify.assert_called_once()
        self.assertEqual(
            response["Location"], f"/system-admin/agencies/{self.agency.pk}/?saved=domain_verified"
        )
        self.assertNotIn(str(other.pk), response["Location"])

    def test_troubleshooting_preselects_only_a_valid_agency_id_from_the_address(self):
        from cya.routing import troubleshoot_views

        path = f"/system-admin/troubleshoot/?agency={self.agency.pk}"
        body = troubleshoot_views.home(self.request(path)).content.decode()
        # #469: the chosen agency is named, with no list to pick from.
        self.assertIn(f"Agency: <strong>{self.agency.name}</strong>", body)
        self.assertIn(f'<input type="hidden" name="agency_id" value="{self.agency.pk}">', body)
        self.assertNotIn('<select id="troubleshoot-agency"', body)
        for agency in ("<x>", new_id()):
            with self.subTest(agency=agency):
                path = f"/system-admin/troubleshoot/?agency={agency}"
                body = troubleshoot_views.home(self.request(path)).content.decode()
                self.assertIn('<select id="troubleshoot-agency"', body)
                self.assertNotIn('type="hidden" name="agency_id"', body)


class RecordAgencyZoneCommandTests(RoutingAuditCleanup, TransactionTestCase):
    """record_agency_zone copies the zone of an entry made before #484, once (TIME-5)."""

    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.agency = make_agency()
        self.rows = Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk)

    def run_command(self):
        out = StringIO()
        call_command("record_agency_zone", str(self.agency.pk), stdout=out)
        return out.getvalue().strip()

    def test_it_records_the_zone_once_and_a_rerun_changes_nothing(self):
        Organization.objects.create(id=self.agency.pk, name="Org", station_zone="America/Chicago")
        self.assertEqual(self.run_command(), "recorded America/Chicago")
        self.assertEqual(self.rows.get().station_zone, "America/Chicago")
        self.assertEqual(self.run_command(), "already recorded America/Chicago")

    def test_a_recorded_zone_that_differs_is_reported_and_left(self):
        self.rows.update(station_zone="America/Denver")
        Organization.objects.create(id=self.agency.pk, name="Org", station_zone="America/Chicago")
        with self.assertRaisesMessage(CommandError, "differs"):
            self.run_command()
        self.assertEqual(self.rows.get().station_zone, "America/Denver")

    def test_a_database_without_one_valid_organization_zone_records_nothing(self):
        with self.assertRaisesMessage(CommandError, "no single organization"):
            self.run_command()
        Organization.objects.create(id=self.agency.pk, name="Org", station_zone="Not/AZone")
        with self.assertRaisesMessage(CommandError, "no single organization"):
            self.run_command()
        self.assertEqual(self.rows.get().station_zone, "")
