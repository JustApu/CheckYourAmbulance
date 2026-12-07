"""Agency migration cya_notifications 0008: the relay's unused recipient columns go (issue #452).

Also covers routing migration 0013 reading an agency relay with and without those columns.
"""

import importlib
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, tag

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.routing import names
from cya.routing.context import ROUTING_ALIAS
from cya.testing.agency import TEST_AGENCY_ID

DROP = importlib.import_module("cya.notifications.migrations.0008_drop_relay_recipients")
MOVE = importlib.import_module("cya.routing.migrations.0013_move_designated_relay")
BEFORE = [("cya_notifications", "0007_notification_requeue_guards")]
ADDRESSES = ("operator_addresses", "deputy_addresses")


def recipient_columns():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'mail_relay' AND COLUMN_NAME IN (%s, %s) ORDER BY COLUMN_NAME",
            list(ADDRESSES),
        )
        return [name for (name,) in cursor.fetchall()]


@tag("migration_rollback")
class RelayRecipientsMigrationTests(TransactionTestCase):
    databases = {"default", ROUTING_ALIAS}

    def setUp(self):
        self.org = Organization.objects.create(
            id=TEST_AGENCY_ID, name="Synthetic relay organization", station_zone="UTC"
        )
        self.latest = MigrationExecutor(connection).loader.graph.leaf_nodes()

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)
        super().tearDown()

    def save_old_relay(self, operator, deputy):
        """A relay row as an agency saved it before 13.0.0, with plain SQL (0007's schema)."""
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO `mail_relay` (id, organization_id, host, port, tls_mode, auth_mode, "
                "username, password_ciphertext, sender, operator_addresses, deputy_addresses, "
                "revision) VALUES (%s, %s, 'smtp-relay.example.test', 587, 'STARTTLS', 'IP', '', "
                "'', 'alerts@example.test', %s, %s, 4)",
                [new_id(), str(self.org.pk), operator, deputy],
            )

    def read_for_move(self):
        agency_id = str(self.org.pk)
        return MOVE.read_agency_relay(agency_id, names.database_name(agency_id))

    def test_reversing_adds_the_columns_back_empty_and_reapplying_drops_them(self):
        self.assertEqual(recipient_columns(), [])
        try:
            MigrationExecutor(connection).migrate(BEFORE)
            self.assertEqual(recipient_columns(), ["deputy_addresses", "operator_addresses"])
        finally:
            MigrationExecutor(connection).migrate(self.latest)
        self.assertEqual(recipient_columns(), [])

    def test_addresses_are_dropped_only_once_routing_0013_is_recorded(self):
        try:
            MigrationExecutor(connection).migrate(BEFORE)
            self.save_old_relay('["operator@example.test"]', '["deputy@example.test"]')
            # While the columns exist, 0013 reads the addresses as they are.
            found = self.read_for_move()
            self.assertEqual(found["operator_addresses"], ["operator@example.test"])
            self.assertEqual(found["deputy_addresses"], ["deputy@example.test"])
            with mock.patch.object(DROP, "routing_moved", return_value=False):
                with self.assertRaisesRegex(DROP.RecipientsNotMoved, "cya_routing 0013"):
                    MigrationExecutor(connection).migrate(self.latest)
            # The check comes first: nothing was dropped.
            self.assertEqual(recipient_columns(), ["deputy_addresses", "operator_addresses"])
            # The test routing database is fully migrated, so it records 0013.
            self.assertTrue(DROP.routing_moved())
        finally:
            MigrationExecutor(connection).migrate(self.latest)
        self.assertEqual(recipient_columns(), [])
        # Once the columns are gone, 0013 still reads the relay, with no addresses.
        found = self.read_for_move()
        self.assertEqual(found["host"], "smtp-relay.example.test")
        self.assertEqual((found["operator_addresses"], found["deputy_addresses"]), ([], []))

    def test_a_relay_without_addresses_never_reads_the_routing_database(self):
        try:
            MigrationExecutor(connection).migrate(BEFORE)
            self.save_old_relay("[]", "[]")
            with mock.patch.object(DROP, "routing_moved", side_effect=AssertionError) as moved:
                MigrationExecutor(connection).migrate(self.latest)
            moved.assert_not_called()
        finally:
            MigrationExecutor(connection).migrate(self.latest)
        self.assertEqual(recipient_columns(), [])

    def test_the_routing_check_reads_django_migrations(self):
        self.assertEqual(DROP.ROUTING_MIGRATION, ("cya_routing", "0013_move_designated_relay"))
        self.assertTrue(DROP.routing_moved())
