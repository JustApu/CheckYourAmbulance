"""Offline negative tests for runtime grants (no production credentials)."""

import unittest

from tools.audit_runtime_verify import (
    ROUTING_RUNTIME_PRIVILEGES,
    validate_routing_runtime_grants,
    validate_runtime_grants,
)


class RuntimeGrantTests(unittest.TestCase):
    def setUp(self):
        self.good = [
            "GRANT USAGE ON *.* TO 'runtime'@'%'",
            "GRANT SELECT, INSERT ON `cya`.`command_receipt` TO 'runtime'@'%'",
            "GRANT SELECT, INSERT ON `cya`.`audit_event` TO 'runtime'@'%'",
        ]

    def test_minimum_grants_accepted(self):
        validate_runtime_grants(self.good, database="cya")

    def test_schema_wide_write_denied(self):
        with self.assertRaises(ValueError):
            validate_runtime_grants(
                self.good + ["GRANT INSERT ON `cya`.* TO 'runtime'@'%'"],
                database="cya",
            )

    def test_update_and_delete_denied(self):
        for privilege in ("UPDATE", "DELETE", "TRIGGER", "ALL PRIVILEGES"):
            with self.subTest(privilege=privilege):
                with self.assertRaises(ValueError):
                    validate_runtime_grants(
                        self.good + [f"GRANT {privilege} ON `cya`.`audit_event` TO 'runtime'@'%'"],
                        database="cya",
                    )

    def test_immutable_session_header_update_denied(self):
        validate_runtime_grants(
            self.good + ["GRANT SELECT, INSERT ON `cya`.`inspection_session` TO 'runtime'@'%'"],
            database="cya",
        )
        with self.assertRaises(ValueError):
            validate_runtime_grants(
                self.good
                + ["GRANT SELECT, INSERT, UPDATE ON `cya`.`inspection_session` TO 'runtime'@'%'"],
                database="cya",
            )

    def test_role_grant_denied(self):
        with self.assertRaises(ValueError):
            validate_runtime_grants(
                self.good + ["GRANT 'editor'@'%' TO 'runtime'@'%'"], database="cya"
            )

    def test_missing_insert_denied(self):
        with self.assertRaises(ValueError):
            validate_runtime_grants(self.good[:2], database="cya")

    def test_organization_allows_only_the_auto_enrollment_column_update(self):
        # Issue #365: Administrators turn auto-enrollment on or off; nothing else on the row.
        for line in (
            "GRANT SELECT, UPDATE (`auto_enroll`) ON `cya`.`organization` TO 'runtime'@'%'",
            "GRANT SELECT, UPDATE (auto_enroll) ON `cya`.`organization` TO 'runtime'@'%'",
            "GRANT SELECT ON `cya`.`organization` TO 'runtime'@'%'",
        ):
            with self.subTest(line=line):
                validate_runtime_grants(self.good + [line], database="cya")
        for line in (
            "GRANT SELECT, UPDATE ON `cya`.`organization` TO 'runtime'@'%'",
            "GRANT UPDATE (`auto_enroll`, `name`) ON `cya`.`organization` TO 'runtime'@'%'",
            "GRANT UPDATE (`active`) ON `cya`.`organization` TO 'runtime'@'%'",
            "GRANT INSERT ON `cya`.`organization` TO 'runtime'@'%'",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON `cya`.`user` TO 'runtime'@'%'",
            "GRANT UPDATE (`auto_enroll`) ON `cya`.`audit_event` TO 'runtime'@'%'",
            "GRANT SELECT (`id`) ON `cya`.`vehicle` TO 'runtime'@'%'",
            "GRANT UPDATE (`auto enroll`) ON `cya`.`organization` TO 'runtime'@'%'",
            "GRANT UPDATE () ON `cya`.`organization` TO 'runtime'@'%'",
        ):
            with self.subTest(line=line):
                with self.assertRaises(ValueError):
                    validate_runtime_grants(self.good + [line], database="cya")

    def test_the_routing_rules_refuse_any_column_privilege(self):
        # Offboarding (#335) changes routing_agency.state only through its records' triggers, so
        # the runtime holds no UPDATE on it, not even on that column (Codex, PR #460).
        for line in (
            "GRANT UPDATE (`state`) ON `cya_routing`.`routing_agency` TO 'web'@'%'",
            "GRANT UPDATE (`name`) ON `cya_routing`.`routing_agency` TO 'web'@'%'",
            "GRANT UPDATE (`state`, `name`) ON `cya_routing`.`routing_agency` TO 'web'@'%'",
            "GRANT SELECT (`id`) ON `cya_routing`.`routing_agency` TO 'web'@'%'",
            "GRANT UPDATE (`state`) ON `cya_routing`.`routing_agency_domain` TO 'web'@'%'",
            "GRANT UPDATE (`state`) ON `cya_routing`.`routing_agency_offboarding` TO 'web'@'%'",
        ):
            with self.subTest(line=line), self.assertRaises(ValueError):
                validate_routing_runtime_grants([line], database="cya_routing", require_all=False)

    def test_grant_option_and_unclassified_or_cross_database_scopes_are_denied(self):
        bad = [
            self.good[-1] + " WITH GRANT OPTION",
            "GRANT SELECT ON `other`.`audit_event` TO 'runtime'@'%'",
            "GRANT SELECT ON `cya`.`unclassified` TO 'runtime'@'%'",
            "GRANT CREATE USER ON *.* TO 'runtime'@'%'",
            "GRANT PROXY ON 'other'@'%' TO 'runtime'@'%'",
            "GRANT EXECUTE ON PROCEDURE `cya`.`unsafe` TO 'runtime'@'%'",
            "SET DEFAULT ROLE 'editor' FOR 'runtime'@'%'",
        ]
        for line in bad:
            with self.subTest(kind=line.split()[0]):
                with self.assertRaises(ValueError):
                    validate_runtime_grants(self.good + [line], database="cya")


class RoutingRuntimeGrantTests(unittest.TestCase):
    """The routing database's runtime login (SPEC 9.0.0 §17.9; issue #371)."""

    def setUp(self):
        self.good = [
            "GRANT USAGE ON *.* TO `cya_web`@`localhost` IDENTIFIED BY PASSWORD '*0'",
            "GRANT SELECT ON `cya_routing`.`routing_agency` TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_agency_offboarding` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_agency_offboarding_end` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT ON `cya_routing`.`routing_agency_drop` TO `cya_web`@`localhost`",
            "GRANT SELECT ON `cya_routing`.`routing_audit_undeliverable` TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_audit_event` TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_audit_outbox` TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_audit_delivery` "
            "TO `cya_web`@`localhost`",
            "GRANT INSERT, SELECT, UPDATE ON `cya_routing`.`routing_system_administrator` "
            "TO `cya_web`@`localhost`",
            "GRANT DELETE, INSERT, SELECT, UPDATE ON `cya_routing`.`routing_agency_domain` "
            "TO `cya_web`@`localhost`",
            "GRANT INSERT, SELECT, UPDATE ON `cya_routing`.`routing_server_relay` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_troubleshoot_access` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_troubleshoot_end` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_troubleshoot_request` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT, UPDATE ON `cya_routing`.`routing_contact_ticket` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT, DELETE ON `cya_routing`.`routing_contact_ticket_entry` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, UPDATE ON `cya_routing`.`routing_contact_retention` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT, UPDATE ON `cya_routing`.`routing_provisioning_request` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT ON `cya_routing`.`routing_provisioning_approval` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_agency_module_change` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT, INSERT ON `cya_routing`.`routing_photo_purge` "
            "TO `cya_web`@`localhost`",
            "GRANT SELECT ON `cya_routing`.`routing_photo_purge_archive_deletion` "
            "TO `cya_web`@`localhost`",
        ]

    def test_the_listed_privileges_are_accepted(self):
        validate_routing_runtime_grants(self.good, database="cya_routing")

    def test_the_agency_rules_refuse_it(self):
        with self.assertRaisesRegex(ValueError, "unclassified runtime table privilege"):
            validate_runtime_grants(self.good, database="cya_routing")

    def test_a_missing_privilege_is_refused_unless_not_yet_required(self):
        for missing in range(1, len(self.good)):
            held = self.good[:missing] + self.good[missing + 1 :]
            with self.subTest(missing=self.good[missing]):
                with self.assertRaisesRegex(ValueError, "missing required routing runtime grants"):
                    validate_routing_runtime_grants(held, database="cya_routing")
                validate_routing_runtime_grants(held, database="cya_routing", require_all=False)

    def test_anything_else_is_refused_even_before_installation(self):
        bad = [
            "GRANT SELECT, UPDATE ON `cya_routing`.`routing_agency` TO `cya_web`@`localhost`",
            "GRANT INSERT ON `cya_routing`.`routing_agency` TO `cya_web`@`localhost`",
            "GRANT UPDATE ON `cya_routing`.`routing_audit_event` TO `cya_web`@`localhost`",
            "GRANT DELETE ON `cya_routing`.`routing_audit_event` TO `cya_web`@`localhost`",
            "GRANT UPDATE ON `cya_routing`.`routing_audit_outbox` TO `cya_web`@`localhost`",
            "GRANT DELETE ON `cya_routing`.`routing_audit_delivery` TO `cya_web`@`localhost`",
            "GRANT DELETE ON `cya_routing`.`routing_system_administrator` TO `cya_web`@`localhost`",
            "GRANT UPDATE ON `cya_routing`.`routing_troubleshoot_access` TO `cya_web`@`localhost`",
            "GRANT DELETE ON `cya_routing`.`routing_troubleshoot_end` TO `cya_web`@`localhost`",
            "GRANT DELETE ON `cya_routing`.`routing_server_relay` TO `cya_web`@`localhost`",
            "GRANT DELETE ON `cya_routing`.`routing_contact_ticket` TO `cya_web`@`localhost`",
            "GRANT UPDATE ON `cya_routing`.`routing_contact_ticket_entry` TO `cya_web`@`localhost`",
            "GRANT INSERT ON `cya_routing`.`routing_contact_retention` TO `cya_web`@`localhost`",
            "GRANT DELETE ON `cya_routing`.`routing_provisioning_request` TO `cya_web`@`localhost`",
            "GRANT SELECT ON `cya_routing`.`django_migrations` TO `cya_web`@`localhost`",
            "GRANT SELECT ON `cya_routing`.* TO `cya_web`@`localhost`",
            "GRANT SELECT ON *.* TO `cya_web`@`localhost`",
            self.good[1] + " WITH GRANT OPTION",
            "GRANT SELECT ON `cyaa0123456789abcdef0123456789abcdef`.`organization` "
            "TO `cya_web`@`localhost`",
            "GRANT `editor` TO `cya_web`@`localhost`",
            "GRANT EXECUTE ON PROCEDURE `cya_routing`.`unsafe` TO `cya_web`@`localhost`",
        ]
        for line in bad:
            for require_all in (True, False):
                with self.subTest(line=line, require_all=require_all):
                    with self.assertRaises(ValueError):
                        validate_routing_runtime_grants(
                            self.good + [line], database="cya_routing", require_all=require_all
                        )

    def test_runtime_privileges_are_narrow_for_admin_and_append_only_audit_rows(self):
        # System-administrator changes use audited TEN-8 services; audit evidence remains
        # append-only. Any additional write capability needs review here.
        self.assertEqual(
            {table: set(names) for table, names in ROUTING_RUNTIME_PRIVILEGES.items()},
            {
                "routing_agency": {"SELECT"},
                "routing_agency_offboarding": {"SELECT", "INSERT"},
                "routing_agency_offboarding_end": {"SELECT", "INSERT"},
                "routing_agency_drop": {"SELECT"},
                "routing_audit_undeliverable": {"SELECT"},
                "routing_audit_event": {"SELECT", "INSERT"},
                "routing_audit_outbox": {"SELECT", "INSERT"},
                "routing_audit_delivery": {"SELECT", "INSERT"},
                "routing_system_administrator": {"SELECT", "INSERT", "UPDATE"},
                "routing_agency_domain": {"SELECT", "INSERT", "UPDATE", "DELETE"},
                "routing_server_relay": {"SELECT", "INSERT", "UPDATE"},
                "routing_troubleshoot_access": {"SELECT", "INSERT"},
                "routing_troubleshoot_end": {"SELECT", "INSERT"},
                "routing_troubleshoot_request": {"SELECT", "INSERT"},
                "routing_contact_ticket": {"SELECT", "INSERT", "UPDATE"},
                "routing_contact_ticket_entry": {"SELECT", "INSERT", "DELETE"},
                "routing_contact_retention": {"SELECT", "UPDATE"},
                "routing_provisioning_request": {"SELECT", "INSERT", "UPDATE"},
                "routing_provisioning_approval": {"SELECT"},
                "routing_agency_module_change": {"SELECT", "INSERT"},
                "routing_photo_purge": {"SELECT", "INSERT"},
                "routing_photo_purge_archive_deletion": {"SELECT"},
            },
        )


if __name__ == "__main__":
    unittest.main()
