"""Reverse and reapply accounts migration 0003, unbound accounts (issue #364)."""

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, tag

from cya.accounts.models import Organization, User

BEFORE = [("cya_accounts", "0002_identity_guards")]


def identity_columns():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COLUMN_NAME, COLLATION_NAME, IS_NULLABLE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'user' "
            "AND COLUMN_NAME IN ('idp_issuer', 'idp_subject') ORDER BY COLUMN_NAME"
        )
        return list(cursor.fetchall())


@tag("migration_rollback")
class UnboundAccountsMigrationTests(TransactionTestCase):
    def tearDown(self):
        # Django's normal cleanup issues DELETE, which the user attribution trigger refuses; the
        # test schema owner may TRUNCATE its disposable database (as in test_locking).
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)
        super().tearDown()

    def latest(self):
        return MigrationExecutor(connection).loader.graph.leaf_nodes()

    def test_reversing_restores_required_binary_columns_and_reapplying_relaxes_them(self):
        latest = self.latest()
        try:
            MigrationExecutor(connection).migrate(BEFORE)
            self.assertEqual(
                identity_columns(),
                [("idp_issuer", "utf8mb4_bin", "NO"), ("idp_subject", "utf8mb4_bin", "NO")],
            )
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assertEqual(
            identity_columns(),
            [("idp_issuer", "utf8mb4_bin", "YES"), ("idp_subject", "utf8mb4_bin", "YES")],
        )

    def test_reversing_stops_while_an_unbound_account_exists(self):
        organization = Organization.objects.create(name="Synthetic org", station_zone="UTC")
        user = User.objects.create(organization=organization, email="admin@example.test")
        latest = self.latest()
        try:
            with self.assertRaises(RuntimeError):
                MigrationExecutor(connection).migrate(BEFORE)
            # The refusal comes first on reverse, so nothing was undone.
            self.assertEqual(
                identity_columns(),
                [("idp_issuer", "utf8mb4_bin", "YES"), ("idp_subject", "utf8mb4_bin", "YES")],
            )
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assertIsNone(User.objects.get(pk=user.pk).idp_subject)
