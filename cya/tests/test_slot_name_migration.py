"""Undo of the schedule slot-name table (issue #878).

A core test, because every module lane runs the tests that undo a migration.
"""

# ruff: noqa: E402
from cya.testing.installed import require_full_install_for_tests

require_full_install_for_tests()

import io
from datetime import UTC, datetime, time
from uuid import uuid4

from django.core.management import call_command
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, tag

from cya.accounts.models import Organization, User
from cya.authorization.roles import grant_initial_crew
from cya.schedules.commands import publish_rule
from cya.schedules.engine import Rule
from cya.schedules.models import ScheduleSlotName


@tag("migration_rollback")
class SlotNameMigrationTests(TransactionTestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Sample Agency", station_zone="UTC")
        with transaction.atomic():
            self.admin = User.objects.create(
                organization=self.org,
                idp_issuer="https://identity.example.test",
                idp_subject="admin",
                email="admin@example.test",
            )
            grant_initial_crew(user=self.admin, command_id=str(uuid4()))
        call_command(
            "bootstrap_administrator",
            organization=self.org.pk,
            user=self.admin.pk,
            stdout=io.StringIO(),
        )

    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)
        super().tearDown()

    def migrate(self, name=None):
        """To a migration of the schedules, or to the newest one of all."""
        executor = MigrationExecutor(connection)
        executor.migrate([("cya_schedules", name)] if name else executor.loader.graph.leaf_nodes())

    def definition(self):
        with connection.cursor() as cursor:
            cursor.execute("SHOW CREATE TABLE `schedule_slot_name`")
            table = sorted(line.strip(" ,") for line in cursor.fetchone()[1].split("\n"))
            cursor.execute("SHOW TRIGGERS LIKE 'schedule_slot_name'")
            return table, sorted(row[0] for row in cursor.fetchall())

    def test_the_undo_round_trips_until_a_slot_has_a_name(self):
        latest = self.definition()
        self.assertEqual(len(latest[1]), 3)
        try:
            self.migrate("0003_vehicle_officer_roles")
            self.assertNotIn("schedule_slot_name", connection.introspection.table_names())
        finally:
            self.migrate()
        self.assertEqual(self.definition(), latest)
        publish_rule(
            organization_id=self.org.pk,
            actor_id=self.admin.pk,
            slot="dawn",
            rule=Rule("UTC", time(6), datetime(2026, 1, 1, tzinfo=UTC)),
            name="Dawn",
            expected_revision=0,
            effective_now=True,
            operation_id=str(uuid4()),
            correlation_id=str(uuid4()),
            request_attempt_id=str(uuid4()),
        )
        try:
            with self.assertRaisesRegex(RuntimeError, "schedule_slot_name holds rows"):
                self.migrate("0003_vehicle_officer_roles")
        finally:
            self.migrate()  # Later migrations may have been undone before the refusal.
        self.assertEqual(self.definition(), latest)
        self.assertEqual(ScheduleSlotName.objects.get().name, "Dawn")
