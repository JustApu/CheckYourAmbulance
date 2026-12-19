from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase

from tools.module_ownership import MODULE_INSTALL_APPS


class ModuleInstallationContractTests(SimpleTestCase):
    def test_module_install_sets_match_migration_graph(self):
        migration_apps = {
            app for app, _name in MigrationLoader(None, ignore_no_migrations=True).graph.nodes
        }
        for module, expected_apps in MODULE_INSTALL_APPS.items():
            with self.subTest(module=module):
                self.assertEqual(set(expected_apps), set(expected_apps) & migration_apps)
