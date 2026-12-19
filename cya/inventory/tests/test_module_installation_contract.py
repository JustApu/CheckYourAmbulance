from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase

from tools.module_ownership import MODULE_APP_ROOTS, MODULE_INSTALL_APPS


class ModuleInstallationContractTests(SimpleTestCase):
    def test_module_install_sets_match_migration_graph(self):
        graph = MigrationLoader(None, ignore_no_migrations=True).graph
        module_apps = {app for apps in MODULE_APP_ROOTS.values() for app in apps}
        for module, expected_apps in MODULE_INSTALL_APPS.items():
            with self.subTest(module=module):
                migration_nodes = {
                    node for node in graph.leaf_nodes() if node[0] in MODULE_APP_ROOTS[module]
                }
                installed = {
                    app
                    for node in migration_nodes
                    for app, _name in graph.forwards_plan(node)
                }
                actual_apps = installed & (module_apps - set(MODULE_APP_ROOTS[module]))
                self.assertEqual(set(expected_apps), actual_apps)
