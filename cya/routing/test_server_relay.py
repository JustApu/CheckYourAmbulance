"""The server relay and alert recipients in the routing database (SPEC 13.0.0 DEP-13; #445).

Covers the audited routing commands, the console page, the host-copy export (routing only) and
the upgrade step that moves the designated organization's relay (migration 0013). No network:
the SMTP transport is StubTransport through CYA_MAIL_RELAY_TRANSPORT.
"""

import importlib
import json
import os
import stat
import tempfile
import threading
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.notifications.models import MailRelay
from cya.notifications.relay import RelayError, SendFailure, decrypt_password, encrypt_password
from cya.notifications.tests.support import NotificationCase
from cya.routing import names, schema, server_relay, server_relay_views, troubleshoot
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import (
    Agency,
    RoutingAuditEvent,
    RoutingAuditOutbox,
    ServerRelay,
    SystemAdministrator,
    TroubleshootAccess,
)
from cya.routing.tests import RoutingAuditCleanup
from cya.testing.agency import TEST_AGENCY_ID

KEY = Fernet.generate_key().decode()
SECRET = "synthetic-server-relay-password-3"  # synthetic
STUB = "cya.routing.test_server_relay.StubTransport"
REASON = "Checklist publication fails for the night shift."
MOVE = importlib.import_module("cya.routing.migrations.0013_move_designated_relay")


class StubTransport:
    """Records what would be sent; `fail` makes the next send raise that code."""

    sent = []
    fail = None

    def send(self, relay, password, recipients, subject, body, headers=None):
        if StubTransport.fail:
            raise SendFailure(StubTransport.fail)
        StubTransport.sent.append(
            {"host": relay.host, "password": password, "to": recipients, "body": body}
        )


def make_admin(active=True):
    return SystemAdministrator.objects.using(ROUTING_ALIAS).create(
        id=new_id(),
        email=f"admin-{new_id()[:8]}@system.example.test",
        active=active,
        deactivated_at=None if active else timezone.now(),
    )


def make_agency(state=Agency.ACTIVE):
    agency_id = new_id()
    return Agency.objects.using(ROUTING_ALIAS).create(
        id=agency_id,
        name=f"Synthetic agency {agency_id[:8]}",
        state=state,
        database_name=f"cyaa{agency_id.replace('-', '')}",
    )


def settings_for(**extra):
    return {
        "host": "smtp-relay.example.test",
        "port": 587,
        "tls_mode": "STARTTLS",
        "auth_mode": "PASSWORD",
        "username": "relay-user",
        "password": SECRET,
        "sender": "alerts@example.test",
        "operator_addresses": "operator@example.test",
        "deputy_addresses": "deputy@example.test\ndeputy2@example.test",
        **extra,
    }


def events(action=None):
    rows = RoutingAuditEvent.objects.using(ROUTING_ALIAS).order_by("recorded_at", "id")
    return list(rows.filter(action=action) if action else rows)


@override_settings(CYA_MAIL_RELAY_KEY=KEY, CYA_MAIL_RELAY_TRANSPORT=STUB)
class ServerRelayCommandTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        StubTransport.sent, StubTransport.fail = [], None
        self.admin = make_admin()

    def save(self, actor=None, base_revision=0, **extra):
        return server_relay.set_server_relay(
            **settings_for(**extra),
            base_revision=base_revision,
            actor_id=str((actor or self.admin).pk),
            operation_id=new_id(),
        )

    def relay(self):
        return ServerRelay.objects.using(ROUTING_ALIAS).get(pk=1)

    def test_a_save_stores_the_relay_and_recipients_and_audits_without_the_password(self):
        self.assertEqual(self.save(), 1)
        relay = self.relay()
        self.assertNotIn(SECRET, relay.password_ciphertext)
        self.assertEqual(decrypt_password(relay.password_ciphertext), SECRET)
        self.assertEqual(relay.operator_addresses, ["operator@example.test"])
        self.assertEqual(relay.deputy_addresses, ["deputy@example.test", "deputy2@example.test"])
        # AC-38(1): the record names the fields changed, never the password or its ciphertext.
        (event,) = events("SERVER_RELAY_CHANGED")
        self.assertEqual(event.actor_id, str(self.admin.pk))
        stored = json.dumps([event.prior_snapshot, event.new_snapshot])
        self.assertNotIn(SECRET, stored)
        self.assertNotIn(relay.password_ciphertext, stored)
        self.assertIs(event.new_snapshot["values"]["password_set"], True)
        self.assertIn("password", event.new_snapshot["values"]["changed_fields"])
        self.assertIsNone(event.agency_id)
        self.assertFalse(RoutingAuditOutbox.objects.using(ROUTING_ALIAS).exists())
        self.save(base_revision=1, password=None, deputy_addresses="deputy@example.test")
        latest = events("SERVER_RELAY_CHANGED")[-1]
        self.assertEqual(latest.new_snapshot["values"]["changed_fields"], ["deputy_addresses"])
        self.assertEqual(self.relay().revision, 2)

    def test_only_an_active_system_administrator_may_save_or_test(self):
        inactive = make_admin(active=False)
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            self.save(actor=inactive)
        self.assertEqual(caught.exception.args[0], "system_admin_actor_inactive")
        self.save()
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            server_relay.request_test(actor_id=str(inactive.pk), operation_id=new_id())
        self.assertEqual(caught.exception.args[0], "system_admin_actor_inactive")
        self.assertEqual(len(events()), 1)

    def test_nothing_changes_while_the_administrator_has_troubleshooting_access_open(self):
        self.save()
        agency = make_agency()
        troubleshoot.open_access(
            administrator_id=str(self.admin.pk),
            agency_id=str(agency.pk),
            scope_kind=TroubleshootAccess.CONFIGURATION,
            scope_ids=[],
            reason=REASON,
            operation_id=new_id(),
        )
        before = len(events())
        for call in (
            lambda: self.save(base_revision=1, host="other.example.test"),
            lambda: server_relay.request_test(actor_id=str(self.admin.pk), operation_id=new_id()),
        ):
            with self.assertRaises(server_relay.ServerRelayRefused) as caught:
                call()
            self.assertEqual(caught.exception.args[0], "troubleshooting_access_open")
        self.assertEqual(self.relay().host, "smtp-relay.example.test")
        self.assertEqual(len(events()), before)
        # Another administrator, with no access open, still can.
        self.save(actor=make_admin(), base_revision=1, host="other.example.test")
        self.assertEqual(self.relay().host, "other.example.test")

    def test_validation_and_a_plaintext_relay_are_refused(self):
        cases = (
            ({"tls_mode": "NONE"}, "without encryption"),
            ({"host": "not a host"}, "host name"),
            ({"sender": "nobody"}, "sender address"),
            ({"operator_addresses": ""}, "at least one operator"),
            ({"deputy_addresses": "bad@"}, "deputy address"),
            ({"password": None}, "enter the relay password"),
        )
        for extra, message in cases:
            with self.subTest(extra=extra), self.assertRaisesRegex(RelayError, message):
                self.save(**extra)
        self.assertFalse(ServerRelay.objects.using(ROUTING_ALIAS).exists())
        self.assertFalse(events())

    def test_a_blank_password_keeps_it_and_ip_authentication_drops_it(self):
        self.save()
        before = self.relay().password_ciphertext
        self.save(base_revision=1, password=None, host="smtp.example.test")
        self.assertEqual(self.relay().password_ciphertext, before)
        self.save(base_revision=2, auth_mode="IP", username="ignored", password="ignored")
        relay = self.relay()
        self.assertEqual((relay.username, relay.password_ciphertext), ("", ""))

    def test_a_retried_save_returns_its_revision_and_changes_nothing_more(self):
        # Codex 2026-12-06: a retry after the save committed replays it, not "changed".
        operation_id = new_id()
        first = server_relay.set_server_relay(
            **settings_for(),
            base_revision=0,
            actor_id=str(self.admin.pk),
            operation_id=operation_id,
        )
        again = server_relay.set_server_relay(
            **settings_for(),
            base_revision=0,
            actor_id=str(self.admin.pk),
            operation_id=operation_id,
        )
        self.assertEqual((first, again), (1, 1))
        self.assertEqual(ServerRelay.objects.using(ROUTING_ALIAS).get().revision, 1)
        self.assertEqual(len(events("SERVER_RELAY_CHANGED")), 1)
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            server_relay.set_server_relay(
                **settings_for(host="other.example.test"),
                base_revision=0,
                actor_id=str(self.admin.pk),
                operation_id=operation_id,
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        # Codex 2026-12-06: the same values over a different base revision are not a replay.
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            server_relay.set_server_relay(
                **settings_for(),
                base_revision=1,
                actor_id=str(self.admin.pk),
                operation_id=operation_id,
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        # Codex 2026-12-06: the same fields with a different password are not a replay.
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            server_relay.set_server_relay(
                **{**settings_for(), "password": "synthetic-other-password-4"},
                base_revision=0,
                actor_id=str(self.admin.pk),
                operation_id=operation_id,
            )
        self.assertEqual(caught.exception.args[0], "operation_id_conflict")
        server_relay.set_server_relay(
            **settings_for(), base_revision=1, actor_id=str(self.admin.pk), operation_id=new_id()
        )
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            server_relay.set_server_relay(
                **settings_for(),
                base_revision=0,
                actor_id=str(self.admin.pk),
                operation_id=operation_id,
            )
        self.assertEqual(caught.exception.args[0], "server_relay_changed")
        self.assertEqual(
            decrypt_password(ServerRelay.objects.using(ROUTING_ALIAS).get().password_ciphertext),
            SECRET,
        )

    def test_a_stale_save_is_refused(self):
        self.save()
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            self.save(base_revision=0, host="other.example.test")
        self.assertEqual(caught.exception.args[0], "server_relay_changed")
        self.assertEqual(self.relay().host, "smtp-relay.example.test")

    def test_the_test_email_goes_to_every_operator_and_deputy_through_the_audited_revision(self):
        with self.assertRaises(server_relay.ServerRelayRefused) as caught:
            server_relay.request_test(actor_id=str(self.admin.pk), operation_id=new_id())
        self.assertEqual(caught.exception.args[0], "server_relay_not_set")
        self.save()
        revision = server_relay.request_test(actor_id=str(self.admin.pk), operation_id=new_id())
        self.assertEqual(server_relay.send_test(revision), "SENT")
        (message,) = StubTransport.sent
        self.assertEqual(message["password"], SECRET)
        self.assertEqual(
            message["to"],
            ["operator@example.test", "deputy@example.test", "deputy2@example.test"],
        )
        self.assertEqual(len(events("SERVER_RELAY_TEST_REQUESTED")), 1)
        self.save(base_revision=1, password=None, host="smtp.example.test")
        self.assertEqual(server_relay.send_test(revision), "CHANGED")
        StubTransport.fail = "a provider message with secrets"
        self.assertEqual(server_relay.send_test(2), "UNKNOWN")
        self.assertEqual(len(StubTransport.sent), 1)


@override_settings(CYA_MAIL_RELAY_KEY=KEY, CYA_MAIL_RELAY_TRANSPORT=STUB)
class ServerMailPageTests(RoutingAuditCleanup, TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        StubTransport.sent, StubTransport.fail = [], None
        self.admin = make_admin()
        self.factory = RequestFactory()

    def request(self, path, data=None):
        request = self.factory.get(path) if data is None else self.factory.post(path, data)
        request.cya_system_admin = self.admin
        return request

    def form(self, operation_id=None, **extra):
        values = settings_for(**extra)
        return {
            "operation_id": operation_id or new_id(),
            "base_revision": "0",
            "host": values["host"],
            "port": str(values["port"]),
            "tls_mode": values["tls_mode"],
            "auth_mode": values["auth_mode"],
            "username": values["username"],
            "password": values["password"],
            "sender": values["sender"],
            "operator": values["operator_addresses"],
            "deputy": values["deputy_addresses"],
        }

    def test_saving_never_shows_the_password_back(self):
        empty = server_relay_views.home(self.request("/system-admin/server-mail/"))
        self.assertContains(empty, "No server relay is saved yet")
        saved = server_relay_views.save(
            self.request("/system-admin/server-mail/save/", self.form())
        )
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(saved["Location"], "/system-admin/server-mail/?saved=1")
        page = server_relay_views.home(self.request("/system-admin/server-mail/?saved=1"))
        html = page.content.decode()
        self.assertIn("Server relay saved.", html)
        self.assertIn("A password is saved and is never shown.", html)
        self.assertIn("deputy2@example.test", html)
        self.assertNotIn(SECRET, html)
        self.assertNotIn(ServerRelay.objects.using(ROUTING_ALIAS).get().password_ciphertext, html)
        self.assertNotRegex(html, r'name="password"[^>]*value=')

    def test_a_refused_save_keeps_what_was_typed_but_not_the_password(self):
        refused = server_relay_views.save(
            self.request("/system-admin/server-mail/save/", self.form(tls_mode="NONE"))
        )
        self.assertContains(refused, "without encryption", status_code=400)
        self.assertContains(refused, 'value="smtp-relay.example.test"', status_code=400)
        self.assertNotContains(refused, SECRET, status_code=400)
        expired = server_relay_views.save(
            self.request("/system-admin/server-mail/save/", self.form(operation_id="nope"))
        )
        self.assertContains(expired, "The form expired.", status_code=400)
        self.assertFalse(ServerRelay.objects.using(ROUTING_ALIAS).exists())

    def test_the_page_is_refused_while_troubleshooting_access_is_open(self):
        server_relay_views.save(self.request("/system-admin/server-mail/save/", self.form()))
        troubleshoot.open_access(
            administrator_id=str(self.admin.pk),
            agency_id=str(make_agency().pk),
            scope_kind=TroubleshootAccess.CONFIGURATION,
            scope_ids=[],
            reason=REASON,
            operation_id=new_id(),
        )
        responses = (
            server_relay_views.home(self.request("/system-admin/server-mail/")),
            server_relay_views.save(
                self.request(
                    "/system-admin/server-mail/save/",
                    self.form(base_revision="1", host="other.example.test"),
                )
            ),
            server_relay_views.test(
                self.request("/system-admin/server-mail/test/", {"operation_id": new_id()})
            ),
        )
        for response in responses:
            self.assertContains(response, "troubleshooting access open", status_code=403)
            self.assertNotContains(response, "operator@example.test", status_code=403)
        self.assertEqual(ServerRelay.objects.using(ROUTING_ALIAS).get().revision, 1)
        self.assertEqual(StubTransport.sent, [])

    def test_an_access_opened_after_the_early_check_still_hides_the_settings(self):
        # Codex's #450 race: the decorator's check passes, then an access opens before the
        # relay is read. The read rechecks under the administrator's row lock and refuses.
        server_relay_views.save(self.request("/system-admin/server-mail/save/", self.form()))
        troubleshoot.open_access(
            administrator_id=str(self.admin.pk),
            agency_id=str(make_agency().pk),
            scope_kind=TroubleshootAccess.CONFIGURATION,
            scope_ids=[],
            reason=REASON,
            operation_id=new_id(),
        )
        real = troubleshoot.current_access

        def opened_after_the_check():
            calls = []

            def current_access(*args, **kwargs):
                calls.append(1)
                return None if len(calls) == 1 else real(*args, **kwargs)

            return mock.patch.object(troubleshoot, "current_access", side_effect=current_access)

        with opened_after_the_check():
            shown = server_relay_views.home(self.request("/system-admin/server-mail/"))
        with opened_after_the_check():
            failed = server_relay_views.save(
                self.request(
                    "/system-admin/server-mail/save/", self.form(base_revision="1", tls_mode="NONE")
                )
            )
        for response in (shown, failed):
            self.assertContains(response, "troubleshooting access open", status_code=403)
            for value in ("operator@example.test", "deputy2@example.test", "smtp-relay"):
                self.assertNotContains(response, value, status_code=403)
        self.assertEqual(ServerRelay.objects.using(ROUTING_ALIAS).get().revision, 1)

    def test_opening_access_waits_while_the_page_reads_the_relay(self):
        # Real lock contention: while console_read holds the administrator's row lock, a
        # concurrent open_access blocks until the read's transaction ends.
        server_relay_views.save(self.request("/system-admin/server-mail/save/", self.form()))
        agency_id = str(make_agency().pk)
        reading, release, opened = threading.Event(), threading.Event(), threading.Event()
        results, errors = {}, []
        real = server_relay.current

        def held_read():
            reading.set()
            release.wait(30)
            return real()

        def page():
            try:
                with mock.patch.object(server_relay, "current", side_effect=held_read):
                    results["page"] = server_relay_views.home(
                        self.request("/system-admin/server-mail/")
                    )
            except Exception as exc:  # reported below
                errors.append(exc)
            finally:
                connections.close_all()

        def open_access():
            try:
                reading.wait(30)
                troubleshoot.open_access(
                    administrator_id=str(self.admin.pk),
                    agency_id=agency_id,
                    scope_kind=TroubleshootAccess.CONFIGURATION,
                    scope_ids=[],
                    reason=REASON,
                    operation_id=new_id(),
                )
                opened.set()
            except Exception as exc:  # reported below
                errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=page), threading.Thread(target=open_access)]
        for thread in threads:
            thread.start()
        self.assertTrue(reading.wait(30))
        self.assertFalse(opened.wait(1.5), "access opened while the page held the lock")
        release.set()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        self.assertTrue(opened.is_set())
        self.assertContains(results["page"], "operator@example.test")

    def test_a_retried_test_request_sends_nothing_more(self):
        # Codex 2026-12-06: a retry with the same operation id is recorded once and sends once.
        server_relay_views.save(self.request("/system-admin/server-mail/save/", self.form()))
        operation_id = new_id()
        first = server_relay_views.test(
            self.request("/system-admin/server-mail/test/", {"operation_id": operation_id})
        )
        again = server_relay_views.test(
            self.request("/system-admin/server-mail/test/", {"operation_id": operation_id})
        )
        self.assertContains(first, "Test email sent to every operator and deputy address.")
        self.assertContains(again, "This test was already requested, so nothing more was sent.")
        self.assertEqual(len(StubTransport.sent), 1)
        self.assertEqual(len(events("SERVER_RELAY_TEST_REQUESTED")), 1)

    def test_the_test_button_reports_a_safe_result(self):
        server_relay_views.save(self.request("/system-admin/server-mail/save/", self.form()))
        sent = server_relay_views.test(
            self.request("/system-admin/server-mail/test/", {"operation_id": new_id()})
        )
        self.assertContains(sent, "Test email sent to every operator and deputy address.")
        StubTransport.fail = "CONNECT_FAILED"
        failed = server_relay_views.test(
            self.request("/system-admin/server-mail/test/", {"operation_id": new_id()})
        )
        self.assertContains(failed, "The relay could not be reached.")
        self.assertEqual(len(events("SERVER_RELAY_TEST_REQUESTED")), 2)

    def test_the_page_has_one_heading(self):
        # The console shell renders the page title as the one <h1> (issue #438).
        page = server_relay_views.home(self.request("/system-admin/server-mail/"))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.content.decode().count("<h1"), 1)

    def test_the_console_links_to_server_mail_and_the_agency_designation_is_gone(self):
        from cya.routing import admin_views, domains_views

        home = admin_views.home(self.request("/system-admin/"))
        self.assertContains(home, 'href="/system-admin/server-mail/"')
        agencies = domains_views.home(self.request("/system-admin/agencies/"))
        self.assertNotContains(agencies, "Set host-alert relay organization")
        self.assertContains(agencies, 'href="/system-admin/server-mail/"')


@override_settings(CYA_MAIL_RELAY_KEY=KEY)
class ServerRelayExportTests(TestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        ServerRelay.objects.using(ROUTING_ALIAS).create(
            id=1,
            host="smtp-relay.example.test",
            port=587,
            tls_mode="STARTTLS",
            auth_mode="PASSWORD",
            username="relay-user",
            password_ciphertext=encrypt_password(SECRET),
            sender="alerts@example.test",
            operator_addresses=["operator@example.test"],
            deputy_addresses=["deputy@example.test", "deputy2@example.test"],
            revision=3,
        )
        self.directory = tempfile.mkdtemp()
        self.output = os.path.join(self.directory, "mail-relay.json")

    def tearDown(self):
        for name in os.listdir(self.directory):
            os.unlink(os.path.join(self.directory, name))
        os.rmdir(self.directory)

    def export(self):
        out = StringIO()
        call_command("export_mail_relay", output=self.output, stdout=out)
        return out.getvalue()

    def test_the_host_copy_is_mode_0600_and_holds_what_alerts_need(self):
        printed = self.export()
        self.assertEqual(printed.strip(), "mail relay host copy written: revision 3")
        self.assertNotIn(SECRET, printed)
        # AC-38(3): root-owned in production (the export runs as root); always mode 0600.
        self.assertEqual(stat.S_IMODE(os.stat(self.output).st_mode), 0o600)
        with open(self.output) as handle:
            copy = json.load(handle)
        self.assertEqual(copy["schema_version"], 2)
        self.assertNotIn("organization_id", copy)
        self.assertEqual(copy["password"], SECRET)
        self.assertEqual(copy["operator_addresses"], ["operator@example.test"])
        self.assertEqual(copy["deputy_addresses"], ["deputy@example.test", "deputy2@example.test"])
        self.assertEqual(copy["tls_mode"], "STARTTLS")

    def test_the_export_reads_no_agency_database(self):
        # AC-38(7): agency changes, suspension or closure never change the host copy.
        self.export()
        with open(self.output) as handle:
            before = handle.read()
        for state in (Agency.ACTIVE, Agency.SUSPENDED, Agency.CLOSED):
            make_agency(state)
        with mock.patch("cya.routing.context.use_agency", side_effect=AssertionError("agency")):
            self.export()
        with open(self.output) as handle:
            self.assertEqual(handle.read(), before)

    def test_a_failed_export_leaves_the_last_good_copy(self):
        self.export()
        with open(self.output) as handle:
            good = handle.read()
        with override_settings(CYA_MAIL_RELAY_KEY=Fernet.generate_key().decode()):
            with self.assertRaisesRegex(CommandError, "previous host copy is unchanged"):
                self.export()
        ServerRelay.objects.using(ROUTING_ALIAS).all().delete()
        with self.assertRaisesRegex(CommandError, "no server relay is set"):
            self.export()
        with open(self.output) as handle:
            self.assertEqual(handle.read(), good)
        self.assertEqual(os.listdir(self.directory), ["mail-relay.json"])


class _Rows:
    """Stands in for the manager of the historical HostAlertRelayAgency model, which the
    current models no longer have (migration 0013 drops it)."""

    def __init__(self, agency_id=None):
        self.rows = [SimpleNamespace(agency_id=agency_id)] if agency_id else []

    def using(self, alias):
        return self

    def all(self):
        return self

    def first(self):
        return self.rows[0] if self.rows else None

    def delete(self):
        self.rows = []


class _Apps:
    def __init__(self, selection):
        self.selection = SimpleNamespace(objects=selection)

    def get_model(self, app_label, name):
        return {
            "HostAlertRelayAgency": self.selection,
            "Agency": Agency,
            "ServerRelay": ServerRelay,
        }[name]


@override_settings(CYA_MAIL_RELAY_KEY=KEY)
class MoveDesignatedRelayTests(NotificationCase):
    """Migration 0013 (AC-38(7)): the designated organization's relay becomes the server relay."""

    databases = {"default", ROUTING_ALIAS}
    EDITOR = SimpleNamespace(connection=SimpleNamespace(alias=ROUTING_ALIAS))

    def make_org(self):
        return Organization.objects.create(
            id=TEST_AGENCY_ID, name="Synthetic relay organization", station_zone="UTC"
        )

    def setUp(self):
        super().setUp()
        agency_id = str(self.org.pk)
        database_name = names.database_name(agency_id)
        with use_agency(agency_id, database_name):
            applied_migrations = schema.database_migrations()
        self.agency = Agency.objects.using(ROUTING_ALIAS).create(
            id=agency_id,
            name="Synthetic relay agency",
            database_name=database_name,
            applied_migrations=applied_migrations,
        )
        # The agency's relay. Its recipient columns are gone (cya_notifications 0008, #452);
        # test_relay_recipients_migration moves a row that still has them.
        self.source = MailRelay.objects.create(
            organization=self.org,
            host="smtp-relay.example.test",
            port=465,
            tls_mode="TLS",
            auth_mode="PASSWORD",
            username="relay-user",
            password_ciphertext=encrypt_password(SECRET),
            sender="alerts@example.test",
            revision=7,
        )

    def move(self, agency_id):
        selection = _Rows(agency_id)
        MOVE.move_designated_relay(_Apps(selection), self.EDITOR)
        return selection

    def test_the_relay_and_password_are_moved_and_the_designation_dropped(self):
        selection = self.move(str(self.agency.pk))
        relay = ServerRelay.objects.using(ROUTING_ALIAS).get(pk=1)
        self.assertEqual(
            (relay.host, relay.port, relay.tls_mode, relay.auth_mode, relay.username),
            ("smtp-relay.example.test", 465, "TLS", "PASSWORD", "relay-user"),
        )
        self.assertEqual(relay.sender, "alerts@example.test")
        # Without the agency's recipient columns (#452) the move still runs; it has none to copy.
        self.assertEqual((relay.operator_addresses, relay.deputy_addresses), ([], []))
        self.assertEqual(relay.revision, 1)
        # Encrypted again, not copied: a new token that still reads as the same password.
        self.assertNotEqual(relay.password_ciphertext, self.source.password_ciphertext)
        self.assertEqual(decrypt_password(relay.password_ciphertext), SECRET)
        self.assertIsNone(selection.first())

    def test_running_it_again_keeps_the_server_relay(self):
        self.move(str(self.agency.pk))
        first = ServerRelay.objects.using(ROUTING_ALIAS).get(pk=1).password_ciphertext
        MailRelay.objects.filter(pk=self.source.pk).update(host="changed.example.test")
        self.move(str(self.agency.pk))
        relay = ServerRelay.objects.using(ROUTING_ALIAS).get(pk=1)
        self.assertEqual(
            (relay.host, relay.password_ciphertext), ("smtp-relay.example.test", first)
        )

    def test_nothing_is_copied_without_a_designation_a_relay_or_an_open_agency(self):
        self.move(None)
        self.assertFalse(ServerRelay.objects.using(ROUTING_ALIAS).exists())
        # A closed agency's state is final (TEN-14 state trigger, #335), so the closed case
        # closes the agency last, after the no-relay case below.
        MailRelay.objects.all().delete()
        self.assertIsNone(self.move(str(self.agency.pk)).first())
        self.assertFalse(ServerRelay.objects.using(ROUTING_ALIAS).exists())
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(state=Agency.CLOSED)
        self.assertIsNone(self.move(str(self.agency.pk)).first())
        self.assertFalse(ServerRelay.objects.using(ROUTING_ALIAS).exists())

    def test_a_suspended_agencys_relay_is_still_moved(self):
        Agency.objects.using(ROUTING_ALIAS).filter(pk=self.agency.pk).update(state=Agency.SUSPENDED)
        self.move(str(self.agency.pk))
        self.assertTrue(ServerRelay.objects.using(ROUTING_ALIAS).exists())

    def test_an_unreadable_password_stops_the_move_before_any_change(self):
        for key in ("", Fernet.generate_key().decode()):
            with self.subTest(key=bool(key)), override_settings(CYA_MAIL_RELAY_KEY=key):
                with self.assertRaises(MOVE.RelayMoveRefused):
                    selection = _Rows(str(self.agency.pk))
                    MOVE.move_designated_relay(_Apps(selection), self.EDITOR)
                self.assertIsNotNone(selection.first())
                self.assertFalse(ServerRelay.objects.using(ROUTING_ALIAS).exists())

    def test_an_ip_relay_moves_with_no_credential(self):
        MailRelay.objects.filter(pk=self.source.pk).update(
            auth_mode="IP", username="", password_ciphertext=""
        )
        self.move(str(self.agency.pk))
        relay = ServerRelay.objects.using(ROUTING_ALIAS).get(pk=1)
        self.assertEqual(
            (relay.auth_mode, relay.username, relay.password_ciphertext), ("IP", "", "")
        )
