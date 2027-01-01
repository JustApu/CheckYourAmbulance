"""Each module installs without the other (issue #720): its own tables, keys and triggers only."""

import os
import re
import subprocess
import sys

from django.conf import settings
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase, tag

from cya.routing import context, names
from cya.routing.context import use_agency
from cya.routing.tests import OTHER_AGENCY_ID
from cya.testing.installed import requires_full_install
from tools.module_ownership import MODULE_APP_ROOTS

FULL = "cya.settings"
SCOPED = "cya.testing.scoped_settings"
READ = (
    "import django; django.setup(); from django.apps import apps; "
    "from cya.routing import registries; "
    "print(*sorted(a.label for a in apps.get_app_configs() if a.label.startswith('cya_'))); "
    "print(*(key for key, _ in registries.REGISTRIES))"
)


def python(code, settings_module, **env):
    """Run code in a new process; settings are read once per process."""
    env = {
        **{k: v for k, v in os.environ.items() if k != "CYA_SCOPED_MODULE"},
        "DJANGO_SETTINGS_MODULE": settings_module,
        **env,
    }
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


class ScopedSettingsTests(SimpleTestCase):
    # Isolated by subscription, with every app installed (issues #805 and #622).
    SHARE_TABLES = frozenset({"vehicle_maintenance", "equipment_maintenance", "purchasing"})

    def test_each_module_loads_with_core_and_the_shared_records_alone(self):
        everything = python(READ, FULL)
        self.assertEqual(everything.returncode, 0, everything.stderr)
        every_app = set(everything.stdout.splitlines()[0].split())
        check = f"{READ}; from django.core.management import call_command; call_command('check')"
        for module in MODULE_APP_ROOTS:
            with self.subTest(module=module):
                found = python(check, SCOPED, CYA_SCOPED_MODULE=module, CYA_DEBUG="1")
                self.assertEqual(found.returncode, 0, found.stderr)
                installed, registries = found.stdout.splitlines()[:2]
                if module in self.SHARE_TABLES:
                    self.assertEqual(set(installed.split()), every_app)
                    self.assertEqual(set(registries.split()), set(MODULE_APP_ROOTS))
                    continue
                absent = {"cya_module_links"}
                for other, apps in MODULE_APP_ROOTS.items():
                    if other != module:
                        absent.update(apps)
                self.assertEqual(set(installed.split()), every_app - absent)
                self.assertEqual(registries, module)

    def test_only_a_debug_run_naming_a_module_may_use_the_scoped_settings(self):
        load = "from django.conf import settings; settings.INSTALLED_APPS"
        for settings_module, env, message in (
            (SCOPED, {"CYA_SCOPED_MODULE": "inventory", "CYA_DEBUG": "0"}, "it needs CYA_DEBUG=1"),
            (SCOPED, {"CYA_SCOPED_MODULE": "", "CYA_DEBUG": "1"}, "must be one of"),
            (SCOPED, {"CYA_SCOPED_MODULE": "core", "CYA_DEBUG": "1"}, "must be one of"),
            (FULL, {"CYA_SCOPED_MODULE": "inventory", "CYA_DEBUG": "1"}, "scoped_settings only"),
        ):
            with self.subTest(settings=settings_module, env=env):
                result = python(load, settings_module, **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(message, result.stderr)


@requires_full_install
@tag("migration_rollback")
class ScopedInstallTests(TransactionTestCase):
    """Migrate one module's apps, and what they depend on, into an empty database."""

    databases = {"default", "routing"}

    def install(self, module):
        name = names.database_name(OTHER_AGENCY_ID)
        physical = context._physical(name)
        self.addCleanup(self.sql, f"DROP DATABASE IF EXISTS `{physical}`")
        self.sql(f"DROP DATABASE IF EXISTS `{physical}`")
        self.sql(f"CREATE DATABASE `{physical}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        selection = use_agency(OTHER_AGENCY_ID, name)
        selection.__enter__()
        self.addCleanup(selection.__exit__, None, None, None)
        executor = MigrationExecutor(connection)
        roots = {*MODULE_APP_ROOTS[module], "cya_stored_files"}
        executor.migrate([node for node in executor.loader.graph.leaf_nodes() if node[0] in roots])

    @staticmethod
    def sql(statement):
        with connections["routing"].cursor() as cursor:
            cursor.execute(statement)

    def rows(self, statement):
        with connection.cursor() as cursor:
            cursor.execute(statement)
            return cursor.fetchall()

    def assert_names_no_absent_table(self, absent):
        tables = {name for (name,) in self.rows("SHOW TABLES")}
        self.assertFalse(tables & absent, "the other module's tables were built")
        triggers = self.rows(
            "SELECT TRIGGER_NAME, ACTION_STATEMENT FROM information_schema.TRIGGERS "
            "WHERE TRIGGER_SCHEMA = DATABASE()"
        )
        self.assertGreater(len(triggers), 100)
        for name, body in triggers:
            read = re.findall(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+`?(\w+)`?", body)
            self.assertLessEqual({table for table in read if table in absent}, set(), name)

    def assert_refused(self, message, statement):
        with self.assertRaisesRegex(DatabaseError, message), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(statement)

    def withdrawal(self, deficiency):
        values = ["UUID()"] * 2 + ["'DRAFT'", "'AMBULANCE'", deficiency, "''", "''", "1"]
        return (
            "INSERT INTO inventory_withdrawal (id, organization_id, status, destination, "
            "deficiency_id, destination_text, notes, revision, created_by_id, created_at) "
            f"VALUES ({', '.join(values)}, UUID(), NOW())"
        )

    def test_inventory_alone(self):
        self.install("inventory")
        self.assert_names_no_absent_table({"vehicle", "item", "deficiency", "check_record"})
        # The link needs cya.module_links; alone, the insert trigger refuses it. Without one, the
        # trigger never reads the missing table (error 1146) and refuses the forged receipt.
        self.assert_refused("goes to the vehicle of its problem", self.withdrawal("UUID()"))
        self.assert_refused("needs its create command", self.withdrawal("NULL"))

    def test_ambulance_checks_alone(self):
        self.install("vehicle_checks")
        self.assert_names_no_absent_table(
            {"catalog_item", "inventory_withdrawal", "property_incident_file"}
        )
        outbox = (
            "INSERT INTO photo_purge_outbox (id, organization_id, stored_file_id, incident_file_id, "
            "command_id, operation_id, request_actor_id, reason, service_identity, job_key, "
            "recorded_at) VALUES (UUID(), UUID(), UUID(), UUID(), UUID(), UUID(), UUID(), "
            "'Synthetic', '', '', NOW())"
        )
        self.assert_refused("photo purge receipt attribution mismatch", outbox)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM photo_purge_outbox"), ((0,),))
