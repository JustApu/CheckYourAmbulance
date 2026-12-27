"""The audit target list agrees with the module registries, and a module's render names no other
module's table (issue #767). cya.tests.test_audit_targets compares the full render with the
database."""

import re

from django.test import SimpleTestCase

from cya.core import audit_targets
from cya.routing import registries
from cya.testing.installed import requires_full_install

# Table names of each module that the other module's render must not mention.
INVENTORY_ONLY_TABLES = audit_targets.tables_of("inventory")
VEHICLE_CHECKS_ONLY_TABLES = audit_targets.tables_of("vehicle_checks")


def _names(text, tables):
    return [t for t in tables if re.search(rf"(?<![a-z_]){re.escape(t)}(?![a-z_])", text)]


class AuditTargetRenderTests(SimpleTestCase):
    def test_the_list_has_44_unique_targets(self):
        types = [target.target_type for target in audit_targets.AUDIT_TARGETS]
        self.assertEqual(len(types), 44)
        self.assertEqual(len(set(types)), 44)

    def test_core_shared_and_inventory_name_no_ambulance_checks_table(self):
        for text in (
            audit_targets.render_check(("inventory",)),
            audit_targets.render_guard(("inventory",)),
        ):
            self.assertEqual(_names(text, VEHICLE_CHECKS_ONLY_TABLES), [])
        self.assertNotIn("'DEFICIENCY'", audit_targets.render_check(("inventory",)))

    def test_core_shared_and_ambulance_checks_name_no_inventory_table(self):
        for text in (
            audit_targets.render_check(("vehicle_checks",)),
            audit_targets.render_guard(("vehicle_checks",)),
        ):
            self.assertEqual(_names(text, INVENTORY_ONLY_TABLES), [])
        self.assertNotIn("'CATALOG_ITEM'", audit_targets.render_check(("vehicle_checks",)))

    def test_core_and_shared_alone_keep_the_core_and_stored_file_targets(self):
        check = audit_targets.render_check(())
        for target_type in ("USER", "ORGANIZATION", "COMMAND_RECEIPT", "STORED_FILE"):
            self.assertIn(f"'{target_type}'", check)
        self.assertNotIn("'DEFICIENCY'", check)

    def test_only_stored_files_are_shared(self):
        """The guard names a shared table in every install, also one without that module's app."""
        self.assertEqual(audit_targets.tables_of(audit_targets.SHARED), ("stored_file",))

    def test_every_owner_is_core_shared_or_a_module_with_a_registry(self):
        owners = {target.module for target in audit_targets.AUDIT_TARGETS}
        self.assertLessEqual(
            owners, {"core", "shared", "vehicle_checks", "inventory"}, "unknown owner"
        )

    @requires_full_install
    def test_the_list_and_the_collected_registries_name_the_same_audit_targets(self):
        listed = {
            target.target_type
            for target in audit_targets.AUDIT_TARGETS
            if target.module != audit_targets.CORE
        }
        merged = set(registries.merged_mapping("AUDIT_TARGET_MODELS"))
        self.assertEqual(merged, listed)
        self.assertEqual(
            {t.target_type for t in audit_targets.AUDIT_TARGETS if t.module == "core"},
            {"USER", "ORGANIZATION", "COMMAND_RECEIPT"},
        )
