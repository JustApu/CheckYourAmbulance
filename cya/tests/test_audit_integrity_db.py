"""Physical tenant, attribution, UUID and JSON checks bypass Python validation."""

from uuid import uuid4

from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, TransactionTestCase, tag
from django.utils import timezone

from cya.accounts.models import Organization, User
from cya.core.audit_schema import inspect_audit_guards, inspect_command_receipt_guards
from cya.core.models import AuditEvent, CommandReceipt
from tools.audit_enforcement import (
    APPEND_ONLY,
    IMMUTABLE_HEADERS,
    MUTABLE,
    VERSIONED,
    append_only_triggers,
    immutable_header_guard,
)

# The audit-table classification frozen by the old core migration 0004 (audit integrity),
# kept here when the migrations were reset (#501). Tables classified after it are listed in
# AuditIntegrityTests.AFTER_BASELINE.
BASELINE = {
    "A": (
        "attachment",
        "audit_event",
        "check_event",
        "check_obligation_link",
        "check_record",
        "check_suspension",
        "checklist_publication",
        "command_receipt",
        "deficiency_affected_item",
        "deficiency_event",
        "deficiency_evidence",
        "deficiency_link",
        "determination_check",
        "engine_hours_entry",
        "kit_inspection",
        "kit_inspection_item",
        "kit_seal_event",
        "notification_delivery_event",
        "notification_outbox",
        "obligation",
        "obligation_determination",
        "obligation_selection",
        "odometer_entry",
        "odometer_obligation",
        "odometer_obligation_link",
        "reading_event",
        "requirement_version",
        "role_grant",
        "roster_member",
        "roster_snapshot",
        "seal_substitution",
        "seal_substitution_obligation",
        "session_event",
        "session_participant",
        "session_roster_correction",
        "status_request",
        "vehicle_status_event",
        "verification_scope_row",
    ),
    "V": (
        "checklist_item_def",
        "checklist_version",
        "compartment",
        "conditional_rule",
        "deficiency_category",
        "na_rule",
        "schedule_rule",
        "shared_satisfaction_rule",
        "stocking_deviation",
        "vehicle_override_item",
        "vehicle_override_version",
        "vehicle_system",
    ),
    "M": (
        "checklist_template",
        "deficiency",
        "deficiency_lock",
        "deficiency_projection",
        "inspection_session",
        "item",
        "item_lock",
        "kit_instance",
        "kit_lock",
        "notification_pref",
        "organization",
        "session_projection",
        "user",
        "user_preference",
        "vehicle",
        "vehicle_lock",
    ),
}


class AuditIntegrityTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Sample Agency", station_zone="UTC")
        self.other_org = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.user = User.objects.create(
            organization=self.org,
            idp_issuer="https://idp.example.test",
            idp_subject="member",
            email="member@example.test",
        )
        self.other_user = User.objects.create(
            organization=self.other_org,
            idp_issuer="https://idp.example.test",
            idp_subject="other",
            email="other@example.test",
        )

    def receipt(self, **changes):
        args = dict(
            organization=self.org,
            actor_user=self.user,
            operation_id=str(uuid4()),
            command_type="TEST",
            request_digest="a" * 64,
            result_schema_version=1,
            response_status=200,
            response_body={"saved": True},
            recorded_at=timezone.now(),
            correlation_id=str(uuid4()),
        )
        args.update(changes)
        return CommandReceipt.objects.create(**args)

    def audit(self, **changes):
        args = dict(
            organization=self.org,
            actor_user=self.user,
            request_attempt_id=str(uuid4()),
            action="TEST",
            outcome="SUCCEEDED",
            roles_at_time=["EMT"],
            recorded_at=timezone.now(),
            correlation_id=str(uuid4()),
        )
        args.update(changes)
        return AuditEvent.objects.create(**args)

    def rejects(self, function, **kwargs):
        with self.assertRaises(DatabaseError), transaction.atomic():
            function(**kwargs)

    def test_database_enforces_receipt_tenant_uuid_version_attribution_and_values(self):
        cases = [
            dict(actor_user=self.other_user),
            dict(operation_id="invalid"),
            dict(operation_id=str(uuid4()).upper()),
            dict(operation_id="12345678-1234-5234-9234-123456789abc"),
            dict(service_identity="scheduler"),
            dict(request_digest="X" * 64),
            dict(response_status=503),
            dict(result_schema_version=2),
            dict(response_body=[]),
            dict(command_type="raw request body"),
            dict(command_type="TEST\n"),
            dict(actor_user=None, service_identity="", job_key=""),
            dict(correlation_id="12345678-1234-4234-1234-123456789abc"),
        ]
        for case in cases:
            with self.subTest(fields=tuple(case)):
                self.rejects(self.receipt, **case)
        self.assertEqual(CommandReceipt.objects.count(), 0)

    def test_database_enforces_audit_tenant_actor_and_receipt_attribution(self):
        receipt = self.receipt()
        other_receipt = self.receipt(organization=self.other_org, actor_user=self.other_user)
        for case in [
            dict(actor_user=self.other_user),
            dict(command=other_receipt),
            dict(command=receipt, actor_user=None, roles_at_time=[]),
            dict(command=receipt, correlation_id=str(uuid4())),
            dict(command=receipt, correlation_id=receipt.correlation_id, action="OTHER_ACTION"),
        ]:
            with self.subTest(fields=tuple(case)):
                self.rejects(self.audit, **case)
        accepted = self.audit(command=receipt, correlation_id=receipt.correlation_id)
        self.assertEqual(accepted.command_id, receipt.pk)

    def test_audit_action_command_type_guard(self):
        roster_receipt = self.receipt(command_type="RECORD_SESSION_ROSTER_CORRECTION")
        other_receipt = self.receipt(command_type="CHECKLIST_PUBLISH")

        auxiliary_actions = [
            "ROSTER_CONFLICT_DETECTED",
            "ROSTER_CONFLICT_NOTIFICATION_DELIVERED",
            "ROSTER_CONFLICT_NOTIFICATION_FAILED",
        ]

        # Positive: auxiliary actions accepted with RECORD_SESSION_ROSTER_CORRECTION
        for action in auxiliary_actions:
            with self.subTest(action=action, case="auxiliary_accepted"):
                event = self.audit(
                    command=roster_receipt,
                    correlation_id=roster_receipt.correlation_id,
                    action=action,
                )
                self.assertEqual(event.command_id, roster_receipt.pk)

        # Negative: auxiliary actions rejected with any other command type
        for action in auxiliary_actions:
            with self.subTest(action=action, case="auxiliary_rejected_other_command"):
                self.rejects(
                    self.audit,
                    command=other_receipt,
                    correlation_id=other_receipt.correlation_id,
                    action=action,
                )

        # Negative: unrelated action rejected with RECORD_SESSION_ROSTER_CORRECTION
        self.rejects(
            self.audit,
            command=roster_receipt,
            correlation_id=roster_receipt.correlation_id,
            action="UNRELATED_ACTION",
        )

        # Positive: primary action matching command_type accepted
        event = self.audit(
            command=roster_receipt,
            correlation_id=roster_receipt.correlation_id,
            action="RECORD_SESSION_ROSTER_CORRECTION",
        )
        self.assertEqual(event.command_id, roster_receipt.pk)

        # Positive: auxiliary actions accepted without command receipt
        for action in auxiliary_actions:
            with self.subTest(action=action, case="auxiliary_without_receipt"):
                event = self.audit(command=None, action=action)
                self.assertIsNone(event.command_id)

    def test_audit_closed_values_targets_and_snapshot_shape(self):
        cases = [
            dict(outcome="unknown"),
            dict(outcome="DENIED"),
            dict(action="TEST\n"),
            dict(target_type="USER", target_id=str(self.other_user.pk)),
            dict(target_type="ORGANIZATION", target_id=str(self.other_org.pk)),
            dict(target_type="UNREGISTERED", target_id=str(self.user.pk)),
            dict(roles_at_time={}),
            dict(roles_at_time=["ROOT"]),
            dict(actor_user=None, roles_at_time=["EMT"]),
            dict(target_type="USER"),
            dict(target_id=str(uuid4())),
            dict(target_type="USER", target_id="invalid"),
            dict(reason_code="raw exception"),
            dict(new_snapshot={}),
            dict(new_snapshot={"schema_version": 2, "values": {}}),
            dict(new_snapshot={"schema_version": 1, "values": []}),
            dict(new_snapshot={"schema_version": "1", "values": {}}),
            dict(new_snapshot={"schema_version": 1, "values": {}, "extra": "field"}),
        ]
        for case in cases:
            with self.subTest(fields=tuple(case)):
                self.rejects(self.audit, **case)
        self.assertEqual(AuditEvent.objects.count(), 0)

    # Tables added to the live manifest after the frozen baseline (BASELINE above), each with
    # its own guards and grants.
    # Listing one here is a deliberate act: an undeclared addition or reclassification fails.
    AFTER_BASELINE = {
        "A": {
            "custom_role_event",  # issue #579: custom-role identity history
            "custom_role_assignment",  # issue #579: receipt-linked user membership history
            "inventory_grant",  # issue #579: append-only, effective-dated permission revisions
            "catalog_event",  # issue #580: immutable catalog history (SPEC 10.6 CAT-5)
            "supplier_event",  # issue #582: immutable supplier history (SPEC 10.6 CAT-8)
            "recipient_event",  # issue #612: immutable recipient history (SPEC 10.13 PROP-4)
            "ledger_transaction",  # issue #584: posted stock transactions (SPEC 10.7 LED-1)
            "ledger_line",  # issue #584: posted ledger lines (SPEC 10.7 LED-1, LED-2)
            "cost_layer",  # issue #586: acquisition cost layers (SPEC 10.7 CST-2)
            "cost_correction",  # issue #586: audited cost corrections (SPEC 10.7 CST-3)
            "catalog_supplier_quote",  # issue #586: dated quoted prices (SPEC 10.6 CAT-8)
            "inventory_receipt_event",  # issue #587: receipt history (SPEC 10.8 MOV-1, AUD-1)
            "receipt_type_event",  # issue #668: receipt-type history (SPEC 10.8 MOV-1, AUD-1)
            "inventory_withdrawal_event",  # issue #590: withdrawal history (SPEC 10.8 MOV-3, AUD-1)
            "inventory_destination_event",  # issue #590: custom destination history (MOV-4)
            "inventory_disposition_event",  # issue #594: disposition history (MOV-3, AUD-1)
            "inventory_disposition_reason_event",  # issue #594: reason history (MOV-11)
            "inventory_transfer_event",  # issue #591: transfer history (SPEC 10.8 MOV-7, AUD-1)
            "inventory_count_group",  # issue #598: blind session worklist, fixed at opening (CNT-1)
            "inventory_count_line",  # issue #598: count lines, never edited (SPEC 10.10 CNT-1)
            "inventory_count_event",  # issue #598: count history (SPEC 10.10 CNT-3, AUD-1)
            "inventory_return",  # issue #593: posted return, written once (SPEC 10.8 MOV-9)
            "inventory_return_line",  # issue #593: return lines, written once (MOV-9, LED-2)
            "inventory_return_event",  # issue #593: return history (SPEC 10.8 MOV-9, AUD-1)
            "inventory_transfer_receipt",  # issue #592: two-stage receipts (SPEC 10.8 MOV-8)
            "inventory_transfer_receipt_line",  # issue #592: what each receipt took in (MOV-8)
            "inventory_transfer_shortfall",  # issue #592: written off when closed short (MOV-8)
            "inventory_discrepancy_event",  # issue #589: discrepancy history (SPEC 10.10 DSC-1)
            "scan_label",  # issue #583: label codes, never reassigned (SPEC 10.6 CAT-9)
            "property_asset_event",  # issue #611: immutable asset history (SPEC 10.13 PROP-2)
            "requirement_binding",  # issue 59 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/59): binds a vehicle's template to a schedule slot
            "shared_satisfaction_rule_member",  # issue 74 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/74): audited rule membership evidence
            # issue 97 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/97): classified now so the contracts catalogue and the manifest agree; the
            # table, its guards and grants arrive with the implementation (issue 92 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/92))
            "kit_assignment_event",
            "kit_seal_designation",  # issue #131: Supervisor- or Administrator-set kit seal designation
            "seal_event",  # issue #131: attributed seal state transitions
            "seal_inspection",  # issue #131: full-inspection and reseal evidence
            "seal_inspection_item",  # issue #131: attributed per-item inspection observations
            "seal_inspection_obligation",  # issue #131: explicit inspected-obligation evidence
            "seal_inspection_kit_count",  # issue #131: cabinet kit-list-line counts
            "seal_inspection_kit_presence",
            "seal_inspection_kit_instance",  # issue #131: kit instances certified by a cabinet count
            "seal_inspection_kit_verification",  # issue #131: nested kit-seal verification evidence
            "kit_definition_publication",  # issue #129: publication of a kit definition version
            "vehicle_kit_list_publication",  # issue #129: publication of a vehicle kit list
            "position_key",  # issue #129: organization-wide compartment and system keys
            "kit_instance_definition",  # issue #129: the kit definition a kit instance has
            "kit_movement",  # issue #607: storage place and note of a kit move (SPEC KMV-2)
            "kit_audit_selection",  # issue #608: one audit program period's selection (KAUD-3)
            "kit_audit_exemption",  # issue #608: a time-limited exemption from audits (KAUD-4)
            "vehicle_activity_event",  # issue #130: vehicle activity history (SPEC 4.8 CFG-1)
            "vehicle_assignment_event",  # issue #202: vehicle crew assignment (SPEC 15.4)
            "vehicle_assignment_limit",  # issue #202: administrator-set maximum assignment length
            "session_resume_limit",  # issue #256: administrator-set inspection resume limit
            "expiry_warning_setting",  # issue #609: expiration warning intervals (SPEC EXW-4)
            "item_alias",  # issue #203: an item's alternate names (SPEC 15.4.0 LOC-3)
            "checklist_cutover",  # issue #220: SPEC 5.0.0 move to vehicle-owned checklists
            "legacy_checklist_map",  # issue #220: SPEC 5.0.0 migration (18.2)
            "legacy_version_map",  # issue #220: SPEC 5.0.0 migration (18.2)
            "legacy_item_def_map",  # issue #220: SPEC 5.0.0 migration (18.2)
            "legacy_position_map",  # issue #220: SPEC 5.0.0 migration (18.2)
            "vehicle_item_requirement",  # issue #256: SPEC 6.0.0 item requirements (CHK-11, 18.3)
            "vehicle_item_requirement_version",  # issue #256: SPEC 6.0.0 item requirements (CHK-11, 18.3)
            "paper_entry_batch",  # issue #9 Part B: SPEC 8.0.0 paper-entry batch header (18.4)
            "paper_entry_performer",  # issue #9 Part B: attributed paper performers (LATE-3)
            "paper_entry_kit_version",  # issue #9 Part B: printed kit-definition versions (LATE-4)
            "paper_entry_invalidation_event",  # issue #9 Part B5: batch invalidation (INV-8)
            "storage_location_event",  # issue #578: immutable location history (SPEC 10.4 STO-4)
            "item_requirement_cutover",  # issue #256: SPEC 6.0.0 item requirements (CHK-11, 18.3)
            "item_requirement_map",  # issue #256: SPEC 6.0.0 item requirements (CHK-11, 18.3)
            "deficiency_place",  # issue #256: place of a loose-item deficiency (18.3 item 2)
            "deficiency_requirement_map",  # issue #256 C3: requirement of a placed deficiency
            "vehicle_position_key",  # issue #220: SPEC 5.0.0 migration (18.2)
            "odometer_threshold",  # issue 79 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/79): administrator-set plausibility threshold revisions
            "notification_requeue",  # issue #224: an administrator sent given-up notification email again
            "notification_read",  # issue 147 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/147): the recipient's read mark on an in-app item
            "deficiency_age_rule",  # issue 150 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/150): administrator-set age highlighting revisions
            # issue 151 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/151): administrator-set acknowledgement maximum
            "deficiency_acknowledgement_rule",
            "deficiency_scope_expansion",  # issue 156 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/156): supervisor-added verification items
            # Issue #343: immutable photo records and purge evidence.
            "deficiency_photo",
            "stored_file",
            "deficiency_photo_event",
            "stored_file_event",
            "photo_purge_outbox",
            "photo_purge_delivery",
        },
        # issue 147 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/147): administrator-set mandatory event/channel pairs
        # issue 14 (https://github.com/JustApu/CheckYourAmbulance/issues/14): administrator overrides of the default recipients
        "M": {
            "custom_role",  # issue #579: current custom Inventory role identity
            "notification_policy",
            "notification_recipient_rule",
            "mail_relay",  # issue #8: the organization's outgoing-mail relay (SPEC DEP-13)
            "obligation_projection",
            "kit_definition",  # issue #129: kit types, key immutable
            "storage_location",  # issue #578: audited current location projection (SPEC 10.4 STO-1)
            "catalog_item",  # issue #580: shared catalog items (SPEC 10.6 CAT-1)
            "catalog_variant",  # issue #580: item variants (SPEC 10.6 CAT-2)
            "catalog_barcode",  # issue #580: barcodes, retired never edited (SPEC 10.6 CAT-1, CAT-9)
            "supplier",  # issue #582: shared supplier directory, never deleted (SPEC 10.6 CAT-8)
            "catalog_supplier_item",  # issue #582: an item's suppliers, never deleted (CAT-8)
            "unit_conversion",  # issue #581: packaging units, retired never edited (CAT-6, CAT-7)
            "recipient",  # issue #612: recipient directory, never deleted (SPEC 10.13 PROP-4)
            "property_asset",  # issue #611: asset record, never deleted (SPEC 10.13 PROP-2, PROP-3)
            "stock_balance",  # issue #584: stock-group balance, moved only by ledger lines (LED-3)
            "receipt_type",  # issue #668: agency receipt types, never deleted (SPEC 10.8 MOV-1)
            "inventory_receipt",  # issue #587: receipt header, frozen once posted (SPEC 10.8 MOV-1)
            "inventory_receipt_line",  # issue #587: receipt lines, draft-only changes (MOV-1)
            "inventory_discrepancy",  # issue #589: current discrepancy state (SPEC 10.10 DSC-1)
            "inventory_destination",  # issue #590: custom destinations, never deleted (MOV-4)
            "inventory_withdrawal",  # issue #590: withdrawal header, frozen once posted (MOV-3)
            "inventory_withdrawal_line",  # issue #590: withdrawal lines, draft-only (MOV-3, MOV-6)
            "inventory_withdrawal_pick",  # issue #590: confirmed stock groups (MOV-2)
            "inventory_disposition_reason",  # issue #594: agency disposition reasons (MOV-11)
            "inventory_disposition",  # issue #594: disposition header, frozen once posted
            "inventory_disposition_line",  # issue #594: disposition lines, draft-only
            "inventory_disposition_pick",  # issue #594: confirmed stock groups (MOV-2)
            "inventory_transfer",  # issue #591: transfer header, frozen once posted (MOV-7)
            "inventory_transfer_line",  # issue #591: transfer lines, draft-only (MOV-3)
            "inventory_transfer_pick",  # issue #591: confirmed stock groups (MOV-2)
            "inventory_count",  # issue #598: count header, closed once (SPEC 10.10 CNT-1, CNT-2)
        },
        # issue 80 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/80): administrator-configured severity levels
        "V": {
            "deficiency_severity",
            "kit_definition_version",  # issue #129: frozen once published
            "kit_definition_item",  # issue #129: kit contents per version
            "checklist_kit_placement",  # issue #129: kit definitions a checklist inspects
            "vehicle_kit_list_version",  # issue #129: a vehicle's kit list, frozen once published
            "vehicle_kit_requirement",  # issue #129: kit list lines (definition, slot, count)
            "kit_audit_program",  # issue #608: audit program revisions (KAUD-1)
        },
    }

    def test_manifest_is_the_frozen_baseline_plus_the_declared_additions(self):
        baseline = BASELINE
        self.assertEqual(len(baseline["A"]), 38)
        for kind, current in (("A", APPEND_ONLY), ("M", MUTABLE), ("V", VERSIONED)):
            self.assertEqual(set(baseline[kind]) | self.AFTER_BASELINE[kind], current)
            self.assertFalse(set(baseline[kind]) & self.AFTER_BASELINE[kind])


@tag("migration_rollback")
class AuditSchemaLifecycleTests(TransactionTestCase):
    def setUp(self):
        self.addCleanup(call_command, "flush", verbosity=0, interactive=False, reset_sequences=True)

    def test_future_unknown_missing_and_noop_triggers_fail_closed(self):
        with connection.cursor() as cursor:
            try:
                cursor.execute("CREATE TABLE unclassified_probe (id INTEGER PRIMARY KEY)")
                with self.assertRaisesRegex(ValueError, "unclassified"):
                    inspect_audit_guards(cursor)
            finally:
                cursor.execute("DROP TABLE IF EXISTS unclassified_probe")
            try:
                cursor.execute("DROP TRIGGER cya_reading_event_bu")
                cursor.execute("DROP TRIGGER cya_reading_event_bd")
                with self.assertRaisesRegex(ValueError, "missing"):
                    inspect_audit_guards(cursor)
                for op, suffix in (("UPDATE", "bu"), ("DELETE", "bd")):
                    cursor.execute(
                        f"CREATE TRIGGER probe_{suffix} BEFORE {op} ON reading_event FOR EACH ROW SET @probe=1"
                    )
                with self.assertRaisesRegex(ValueError, "missing"):
                    inspect_audit_guards(cursor)
                for suffix in ("bu", "bd"):
                    cursor.execute(f"DROP TRIGGER probe_{suffix}")
                for sql in append_only_triggers("reading_event"):
                    cursor.execute(sql)
                self.assertEqual(
                    inspect_audit_guards(cursor),
                    {
                        "role_grant",
                        "audit_event",
                        "command_receipt",
                        "checklist_publication",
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
                        "deficiency_photo",
                        "stored_file",
                        "deficiency_photo_event",
                        "stored_file_event",
                        "photo_purge_outbox",
                        "photo_purge_delivery",
                        "deficiency_age_rule",
                        "deficiency_acknowledgement_rule",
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
                        "custom_role_event",
                        "custom_role_assignment",
                        "inventory_grant",
                        "storage_location_event",
                        "catalog_event",
                        "supplier_event",
                        "recipient_event",
                        "ledger_transaction",
                        "ledger_line",
                        "cost_layer",
                        "cost_correction",
                        "catalog_supplier_quote",
                        "inventory_discrepancy_event",
                        "scan_label",
                        "property_asset_event",
                        "inventory_receipt_event",
                        "receipt_type_event",
                        "inventory_withdrawal_event",
                        "inventory_destination_event",
                        "inventory_disposition_event",
                        "inventory_disposition_reason_event",
                        "inventory_transfer_event",
                        "inventory_count_group",
                        "inventory_count_line",
                        "inventory_count_event",
                        "inventory_return",
                        "inventory_return_line",
                        "inventory_return_event",
                        "inventory_transfer_receipt",
                        "inventory_transfer_receipt_line",
                        "inventory_transfer_shortfall",
                    },
                )
            finally:
                for suffix in ("bu", "bd"):
                    cursor.execute(f"DROP TRIGGER IF EXISTS probe_{suffix}")
                    cursor.execute(f"DROP TRIGGER IF EXISTS cya_reading_event_{suffix}")
                for sql in append_only_triggers("reading_event"):
                    cursor.execute(sql)

    def test_header_template_rejects_case_only_and_null_to_value_changes(self):
        # A temporary comparison probe on a lock table not yet built, not committed feature schema.
        columns = ("id", "organization_id") + IMMUTABLE_HEADERS["vehicle_lock"]
        with connection.cursor() as cursor:
            try:
                cursor.execute(
                    "CREATE TABLE vehicle_lock ("
                    + ",".join(f"`{name}` TEXT NULL" for name in columns)
                    + ") COLLATE utf8mb4_unicode_ci"
                )
                cursor.execute(immutable_header_guard("vehicle_lock"))
                cursor.execute(
                    "INSERT INTO vehicle_lock (id,organization_id,vehicle_id) "
                    "VALUES ('synthetic','synthetic','Name')"
                )
                cursor.execute("INSERT INTO vehicle_lock (id,organization_id) VALUES ('empty','o')")
                for sql in (
                    "UPDATE vehicle_lock SET vehicle_id='name' WHERE id='synthetic'",
                    "UPDATE vehicle_lock SET vehicle_id='x' WHERE id='empty'",
                ):
                    with self.assertRaises(DatabaseError) as caught:
                        cursor.execute(sql)
                    self.assertEqual(caught.exception.args[0], 1644)
                cursor.execute("UPDATE vehicle_lock SET vehicle_id='Name' WHERE id='synthetic'")
                cursor.execute("SELECT vehicle_id FROM vehicle_lock WHERE id='empty'")
                self.assertEqual(cursor.fetchone(), (None,))
            finally:
                cursor.execute("DROP TABLE IF EXISTS vehicle_lock")

    def test_every_audited_table_has_its_guards_and_organization_keys(self):
        with connection.cursor() as cursor:
            self.assertEqual(
                inspect_audit_guards(cursor),
                {
                    "command_receipt",
                    "audit_event",
                    "role_grant",
                    "checklist_publication",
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
                    "deficiency_photo",
                    "stored_file",
                    "deficiency_photo_event",
                    "stored_file_event",
                    "photo_purge_outbox",
                    "photo_purge_delivery",
                    "deficiency_age_rule",
                    "deficiency_acknowledgement_rule",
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
                    "custom_role_event",
                    "custom_role_assignment",
                    "inventory_grant",
                    "storage_location_event",
                    "catalog_event",
                    "supplier_event",
                    "recipient_event",
                    "ledger_transaction",
                    "ledger_line",
                    "cost_layer",
                    "cost_correction",
                    "catalog_supplier_quote",
                    "inventory_discrepancy_event",
                    "scan_label",
                    "property_asset_event",
                    "inventory_receipt_event",
                    "receipt_type_event",
                    "inventory_withdrawal_event",
                    "inventory_destination_event",
                    "inventory_disposition_event",
                    "inventory_disposition_reason_event",
                    "inventory_transfer_event",
                    "inventory_count_group",
                    "inventory_count_line",
                    "inventory_count_event",
                    "inventory_return",
                    "inventory_return_line",
                    "inventory_return_event",
                    "inventory_transfer_receipt",
                    "inventory_transfer_receipt_line",
                    "inventory_transfer_shortfall",
                },
            )
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.REFERENTIAL_CONSTRAINTS WHERE CONSTRAINT_SCHEMA=DATABASE() AND CONSTRAINT_NAME IN ('receipt_actor_org_fk','audit_actor_org_fk','audit_command_org_fk')"
            )
            self.assertEqual(cursor.fetchone()[0], 3)

    def test_command_receipt_guard_lifecycle(self):
        with connection.cursor() as cursor:
            # 1. A table with command_id and no trigger fails
            try:
                cursor.execute(
                    "CREATE TABLE cmd_probe ("
                    "id INT PRIMARY KEY, "
                    "organization_id CHAR(36), "
                    "command_id CHAR(36), "
                    "actor_user_id CHAR(36), "
                    "recorded_at DATETIME(6)"
                    ")"
                )
                with self.assertRaisesRegex(
                    ValueError, r"missing command receipt insert guards: \['cmd_probe'\]"
                ):
                    inspect_command_receipt_guards(cursor)

                # 2. A trigger that does not reference command_receipt fails
                cursor.execute(
                    "CREATE TRIGGER cmd_probe_bi BEFORE INSERT ON cmd_probe "
                    "FOR EACH ROW SET @dummy = 1"
                )
                with self.assertRaisesRegex(
                    ValueError, r"missing command receipt insert guards: \['cmd_probe'\]"
                ):
                    inspect_command_receipt_guards(cursor)
                cursor.execute("DROP TRIGGER cmd_probe_bi")

                # 2b. A no-op trigger that merely assigns keyword text fails (Finding 2)
                cursor.execute(
                    "CREATE TRIGGER cmd_probe_bi BEFORE INSERT ON cmd_probe "
                    "FOR EACH ROW SET @dummy = 'command_receipt organization_id actor_user_id recorded_at command_type'"
                )
                with self.assertRaisesRegex(
                    ValueError, r"missing command receipt insert guards: \['cmd_probe'\]"
                ):
                    inspect_command_receipt_guards(cursor)
                cursor.execute("DROP TRIGGER cmd_probe_bi")

                # 2c. A non-enforcing receipt lookup and unreachable rejection fails
                cursor.execute(
                    "CREATE TRIGGER cmd_probe_bi BEFORE INSERT ON cmd_probe "
                    "FOR EACH ROW BEGIN "
                    "IF FALSE THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'unreachable'; END IF; "
                    "SET @dummy = (SELECT COUNT(*) FROM command_receipt r "
                    "WHERE r.id = NEW.command_id AND r.organization_id = NEW.organization_id "
                    "AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at = NEW.recorded_at "
                    "AND r.command_type = 'CMD_PROBE'); END"
                )
                with self.assertRaisesRegex(
                    ValueError, r"missing command receipt insert guards: \['cmd_probe'\]"
                ):
                    inspect_command_receipt_guards(cursor)
                cursor.execute("DROP TRIGGER cmd_probe_bi")

                # 2d. A trigger with receipt binding in the signal condition but predicates outside in an inert statement fails predicate check
                cursor.execute(
                    "CREATE TRIGGER cmd_probe_bi BEFORE INSERT ON cmd_probe "
                    "FOR EACH ROW BEGIN "
                    "IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id) THEN "
                    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'missing'; END IF; "
                    "SET @dummy = (SELECT COUNT(*) FROM command_receipt r "
                    "WHERE r.organization_id = NEW.organization_id "
                    "AND r.actor_user_id <=> NEW.actor_user_id AND r.recorded_at = NEW.recorded_at "
                    "AND r.command_type = 'CMD_PROBE'); END"
                )
                with self.assertRaisesRegex(
                    ValueError,
                    r"missing command receipt trigger predicates: \{'cmd_probe': \['organization_id', 'actor', 'recorded_at', 'command_type'\]\}",
                ):
                    inspect_command_receipt_guards(cursor)
                cursor.execute("DROP TRIGGER cmd_probe_bi")

                # 3. A trigger referencing command_receipt but missing predicates fails
                cursor.execute(
                    "CREATE TRIGGER cmd_probe_bi BEFORE INSERT ON cmd_probe "
                    "FOR EACH ROW BEGIN "
                    "IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id) THEN "
                    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'missing'; END IF; END"
                )
                with self.assertRaisesRegex(
                    ValueError,
                    r"missing command receipt trigger predicates: \{'cmd_probe': \['organization_id', 'actor', 'recorded_at', 'command_type'\]\}",
                ):
                    inspect_command_receipt_guards(cursor)
                cursor.execute("DROP TRIGGER cmd_probe_bi")

                # 4. A trigger with all required predicates passes
                cursor.execute(
                    "CREATE TRIGGER cmd_probe_bi BEFORE INSERT ON cmd_probe "
                    "FOR EACH ROW BEGIN "
                    "IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id "
                    "AND r.organization_id = NEW.organization_id "
                    "AND r.actor_user_id <=> NEW.actor_user_id "
                    "AND r.recorded_at = NEW.recorded_at "
                    "AND r.command_type = 'CMD_PROBE') THEN "
                    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'attribution mismatch'; END IF; END"
                )
                guarded = inspect_command_receipt_guards(cursor)
                self.assertIn("cmd_probe", guarded)
            finally:
                cursor.execute("DROP TABLE IF EXISTS cmd_probe")

            # 5. Worker columns (service_identity, job_key) require worker predicates
            try:
                cursor.execute(
                    "CREATE TABLE cmd_worker_probe ("
                    "id INT PRIMARY KEY, "
                    "organization_id CHAR(36), "
                    "command_id CHAR(36), "
                    "actor_user_id CHAR(36), "
                    "service_identity VARCHAR(64), "
                    "job_key VARCHAR(64), "
                    "recorded_at DATETIME(6)"
                    ")"
                )
                cursor.execute(
                    "CREATE TRIGGER cmd_worker_probe_bi BEFORE INSERT ON cmd_worker_probe "
                    "FOR EACH ROW BEGIN "
                    "IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id "
                    "AND r.organization_id = NEW.organization_id "
                    "AND r.actor_user_id <=> NEW.actor_user_id "
                    "AND r.recorded_at = NEW.recorded_at "
                    "AND r.command_type = 'CMD_PROBE') THEN "
                    "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'attribution mismatch'; END IF; END"
                )
                with self.assertRaisesRegex(
                    ValueError,
                    r"missing command receipt trigger predicates: \{'cmd_worker_probe': \['service_identity', 'job_key'\]\}",
                ):
                    inspect_command_receipt_guards(cursor)
            finally:
                cursor.execute("DROP TABLE IF EXISTS cmd_worker_probe")

            # 6. An exempt table that lacks a rejecting receipt guard fails (Finding 1)
            try:
                cursor.execute(
                    "CREATE TABLE exempt_probe (id INT PRIMARY KEY, command_id CHAR(36))"
                )
                exemptions = {
                    "exempt_probe": "deliberately exempt probe table",
                }
                with self.assertRaisesRegex(
                    ValueError, r"missing command receipt insert guards: \['exempt_probe'\]"
                ):
                    inspect_command_receipt_guards(cursor, exemptions=exemptions)
            finally:
                cursor.execute("DROP TABLE IF EXISTS exempt_probe")
