"""MariaDB schema inspection for the append-only contract and command receipt guards."""

from django.db import connection
from django.test import TestCase

from cya.core.audit_schema import (
    COMMAND_RECEIPT_GUARD_EXEMPTIONS,
    FRAMEWORK_TABLES,
    inspect_audit_guards,
    inspect_command_receipt_guards,
)
from cya.routing import registries
from cya.testing.installed import requires_full_install


class PhysicalAuditManifestTests(TestCase):
    @requires_full_install
    def test_every_existing_append_only_table_has_both_guards(self):
        with connection.cursor() as cursor:
            self.assertEqual(
                inspect_audit_guards(cursor),
                {
                    "command_receipt",
                    "audit_event",
                    "role_grant",
                    "maintenance_grant",
                    "maintenance_alert",
                    "maintenance_alert_event",
                    "maintenance_contract_alert",
                    "maintenance_contract_alert_event",
                    "maintenance_contract_link",
                    "maintenance_contract_subject",
                    "maintenance_contract_coverage",
                    "maintenance_contract_cost",
                    "maintenance_contract_term",
                    "maintenance_contract_reason",
                    "maintenance_contract_version",
                    "maintenance_contract",
                    "maintenance_file_event",
                    "maintenance_file",
                    "maintenance_problem_link",
                    "maintenance_completion",
                    "maintenance_work_line",
                    "maintenance_work_version",
                    "maintenance_work",
                    "maintenance_rule_version",
                    "maintenance_rule",
                    "maintenance_template",
                    "maintenance_setting",
                    "custom_role_event",
                    "custom_role_assignment",
                    "checklist_publication",
                    "checklist_cutover",
                    "legacy_checklist_map",
                    "legacy_version_map",
                    "legacy_item_def_map",
                    "legacy_position_map",
                    "vehicle_item_requirement",
                    "vehicle_item_requirement_version",
                    "item_requirement_cutover",
                    "item_requirement_map",
                    "deficiency_place",
                    "deficiency_requirement_map",
                    "vehicle_position_key",
                    "roster_snapshot",
                    "roster_member",
                    "session_roster_correction",
                    "session_participant",
                    "session_event",
                    "obligation_determination",
                    "vehicle_status_event",
                    "notification_outbox",
                    "notification_delivery_event",
                    "notification_requeue",
                    "notification_read",
                    "status_request",
                    "requirement_binding",
                    "requirement_version",
                    "obligation",
                    "obligation_selection",
                    "odometer_obligation",
                    "odometer_entry",
                    "engine_hours_entry",
                    "reading_event",
                    "odometer_obligation_link",
                    "odometer_threshold",
                    "check_record",
                    "check_event",
                    "check_obligation_link",
                    "determination_check",
                    "deficiency_affected_item",
                    "deficiency_event",
                    "deficiency_evidence",
                    "deficiency_link",
                    "deficiency_age_rule",
                    "deficiency_acknowledgement_rule",
                    "deficiency_photo",
                    "stored_file",
                    "deficiency_photo_event",
                    "stored_file_event",
                    "photo_purge_outbox",
                    "photo_purge_delivery",
                    "verification_scope_row",
                    "deficiency_scope_expansion",
                    "check_suspension",
                    "shared_satisfaction_rule_member",
                    "kit_assignment_event",
                    "kit_seal_designation",
                    "vehicle_activity_event",
                    "vehicle_assignment_event",
                    "vehicle_assignment_limit",
                    "session_resume_limit",
                    "expiry_warning_setting",
                    "item_alias",
                    "checklist_draft_discard",
                    "schedule_slot_name",
                    "seal_event",
                    "seal_substitution",
                    "seal_substitution_obligation",
                    "seal_inspection",
                    "seal_inspection_item",
                    "seal_inspection_obligation",
                    "seal_inspection_kit_count",
                    "seal_inspection_kit_presence",
                    "seal_inspection_kit_instance",
                    "seal_inspection_kit_verification",
                    "kit_definition_publication",
                    "kit_definition_draft_discard",
                    "vehicle_kit_list_publication",
                    "position_key",
                    "kit_instance_definition",
                    "kit_movement",
                    "kit_audit_selection",
                    "kit_audit_exemption",
                    "paper_entry_batch",
                    "paper_entry_performer",
                    "paper_entry_kit_version",
                    "paper_entry_invalidation_event",
                }
                | frozenset(registries.merged_set("APPEND_ONLY_TABLES")),
            )

    @requires_full_install
    def test_every_table_with_command_id_has_receipt_insert_guard(self):
        with connection.cursor() as cursor:
            # Enumerate every table with command_id directly from information_schema
            cursor.execute(
                "SELECT c.TABLE_NAME "
                "FROM information_schema.COLUMNS c "
                "JOIN information_schema.TABLES t "
                "  ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME "
                "WHERE c.TABLE_SCHEMA = DATABASE() AND t.TABLE_TYPE = 'BASE TABLE' "
                "  AND c.COLUMN_NAME = 'command_id'"
            )
            discovered_tables = {
                row[0] for row in cursor.fetchall() if row[0] not in FRAMEWORK_TABLES
            }

            guarded_tables = inspect_command_receipt_guards(cursor)

            # Table list is not hand-maintained; every table with command_id is covered automatically
            self.assertEqual(guarded_tables, discovered_tables)

            # The four conditions tables from issue 94 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/94) are guaranteed covered and pass
            self.assertTrue(
                {
                    "conditional_rule",
                    "roster_snapshot",
                    "session_roster_correction",
                    "obligation_determination",
                }
                <= guarded_tables
            )
            self.assertIn("audit_event", guarded_tables)

    def test_command_receipt_guard_exemptions_have_documented_reasons(self):
        self.assertIn("audit_event", COMMAND_RECEIPT_GUARD_EXEMPTIONS)
        for table, reason in COMMAND_RECEIPT_GUARD_EXEMPTIONS.items():
            self.assertIsInstance(reason, str)
            self.assertTrue(
                len(reason.strip()) > 10,
                f"Exemption for {table} must provide a descriptive reason",
            )

    def test_unexempted_audit_event_fails_predicate_check(self):
        with connection.cursor() as cursor:
            with self.assertRaisesRegex(
                ValueError,
                r"missing command receipt trigger predicates: \{'audit_event': \['organization_id', 'recorded_at'\]\}",
            ):
                inspect_command_receipt_guards(
                    cursor,
                    exemptions={
                        table: reason
                        for table, reason in COMMAND_RECEIPT_GUARD_EXEMPTIONS.items()
                        if table != "audit_event"
                    },
                )

    def test_empty_exemption_reason_is_refused(self):
        with connection.cursor() as cursor:
            with self.assertRaisesRegex(
                ValueError, r"exemption for table 'audit_event' must provide an explanatory reason"
            ):
                inspect_command_receipt_guards(cursor, exemptions={"audit_event": "   "})

    def test_audit_event_retains_rejecting_receipt_guard(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TRIGGER_NAME, ACTION_STATEMENT "
                "FROM information_schema.TRIGGERS "
                "WHERE TRIGGER_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = 'audit_event' "
                "  AND ACTION_TIMING = 'BEFORE' AND EVENT_MANIPULATION = 'INSERT'"
            )
            triggers = cursor.fetchall()
            statements = " ".join(statement for _, statement in triggers)
            self.assertIn("cya_audit_attribution_bi", [name for name, _ in triggers])
            self.assertIn("SIGNAL SQLSTATE '45000'", statements)
            self.assertIn("command_receipt", statements)
