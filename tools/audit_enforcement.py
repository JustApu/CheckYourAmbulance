"""Stack-independent audit schema enforcement helpers (issue 23 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/23)).

Generated SQL is for a schema-owner migration, never the runtime account.
The runtime's effective grants must be verified against MariaDB itself.
"""

from __future__ import annotations

APPEND_ONLY = frozenset(
    """role_grant item_alias kit_movement vehicle_status_event vehicle_activity_event vehicle_assignment_event vehicle_assignment_limit session_resume_limit expiry_warning_setting status_request checklist_publication checklist_cutover legacy_checklist_map legacy_version_map legacy_item_def_map legacy_position_map vehicle_item_requirement vehicle_item_requirement_version item_requirement_cutover item_requirement_map vehicle_position_key requirement_binding requirement_version obligation obligation_selection obligation_determination determination_check session_participant session_event roster_snapshot roster_member session_roster_correction odometer_entry engine_hours_entry reading_event odometer_obligation odometer_obligation_link odometer_threshold check_record check_event check_obligation_link shared_satisfaction_rule_member deficiency_affected_item deficiency_place deficiency_requirement_map deficiency_event deficiency_evidence deficiency_link deficiency_age_rule deficiency_acknowledgement_rule deficiency_photo stored_file deficiency_photo_event stored_file_event photo_purge_outbox photo_purge_delivery verification_scope_row deficiency_scope_expansion check_suspension kit_seal_event seal_event seal_inspection seal_inspection_item seal_inspection_obligation seal_inspection_kit_count seal_inspection_kit_presence seal_inspection_kit_instance seal_inspection_kit_verification kit_assignment_event kit_seal_designation kit_definition_publication vehicle_kit_list_publication position_key kit_instance_definition kit_inspection kit_inspection_item seal_substitution seal_substitution_obligation paper_entry_batch paper_entry_performer paper_entry_kit_version paper_entry_invalidation_event command_receipt audit_event notification_outbox notification_delivery_event notification_requeue notification_read attachment storage_location_event kit_audit_selection kit_audit_exemption custom_role_event custom_role_assignment inventory_grant catalog_event supplier_event recipient_event ledger_transaction ledger_line cost_layer cost_correction catalog_supplier_quote scan_label inventory_receipt_event receipt_type_event inventory_discrepancy_event property_asset_event inventory_withdrawal_event inventory_destination_event inventory_disposition_reason_event inventory_disposition_event inventory_count_group inventory_count_line inventory_count_event inventory_return inventory_return_line inventory_return_event inventory_transfer_event inventory_transfer_receipt inventory_transfer_receipt_line inventory_transfer_shortfall""".split()
)
VERSIONED = frozenset(
    """compartment vehicle_system checklist_version checklist_item_def vehicle_override_version vehicle_override_item schedule_rule conditional_rule na_rule shared_satisfaction_rule stocking_deviation deficiency_category deficiency_severity kit_definition_version kit_definition_item checklist_kit_placement vehicle_kit_list_version vehicle_kit_requirement kit_audit_program""".split()
)
MUTABLE = frozenset(
    """organization user user_preference custom_role vehicle kit_instance kit_definition checklist_template item inspection_session deficiency notification_pref notification_policy notification_recipient_rule mail_relay item_lock kit_lock vehicle_lock deficiency_lock session_projection deficiency_projection obligation_projection storage_location catalog_item catalog_variant catalog_barcode supplier catalog_supplier_item unit_conversion recipient stock_balance receipt_type inventory_receipt inventory_receipt_line inventory_discrepancy property_asset inventory_destination inventory_withdrawal inventory_withdrawal_line inventory_withdrawal_pick inventory_disposition_reason inventory_disposition inventory_disposition_line inventory_disposition_pick inventory_count inventory_transfer inventory_transfer_line inventory_transfer_pick""".split()
)

# The routing database (SPEC 9.0.0 TEN-2) is classified separately: its tables never appear in an
# agency database, and an agency's tables never appear in it. routing_audit_event is the routing
# audit log (TEN-9; issue #368); routing_agency is the agency register, changed only by operator
# commands in the schema-owner role; offboarding (TEN-14; issue #335) changes its state only through
# the triggers of its append-only start and end records (migration cya_routing 0015) and, for the
# drop, the schema owner's drop job. Offboarding starts, ends, warnings, drops, drop confirmations,
# backup-deletion receipts and checks, and undeliverable outbox records are append-only.
# System-administrator lifecycle rows are mutable only through
# audited TEN-8 services. Troubleshooting access, its end (TEN-8; issue #369) and the requests
# made during a view-as access (TEN-15; issue #415) are append-only, and so are an agency's
# time-zone changes and their ends (TIME-5; issue #481), which only the schema owner writes. Contact tickets, their
# entries and retention periods (TEN-16; issue #425) are mutable only through the audited ticket
# services. Provisioning requests (SPEC 15.0.0 TEN-10; issue #478) change only their state, along
# the transitions their trigger allows (migration cya_routing 0020); an operator's approval of one
# (SPEC 15.3.0) and the job's record of each change it makes are append-only.
ROUTING_APPEND_ONLY = frozenset(
    {
        "routing_audit_event",
        "routing_audit_outbox",
        "routing_audit_delivery",
        "routing_troubleshoot_access",
        "routing_troubleshoot_end",
        "routing_troubleshoot_request",
        "routing_agency_offboarding",
        "routing_agency_offboarding_end",
        "routing_agency_offboarding_notice",
        "routing_agency_offboarding_warning",
        "routing_agency_drop",
        "routing_agency_drop_confirmed",
        "routing_backup_deletion_receipt",
        "routing_backup_deletion_check",
        "routing_audit_undeliverable",
        "routing_agency_zone_change",
        "routing_agency_zone_change_end",
        "routing_agency_zone_change_notice",
        # SPEC 16.0.0 TEN-7 (issue #541): module subscriptions.
        "routing_agency_module_change",
        "routing_provisioning_approval",
        "routing_provisioning_job_change",
        "routing_photo_purge",
        "routing_photo_purge_archive_deletion",
    }
)
ROUTING_MUTABLE = frozenset(
    {
        "routing_agency",
        "routing_system_administrator",
        "routing_agency_domain",
        "routing_server_relay",
        "routing_contact_ticket",
        "routing_contact_ticket_entry",
        "routing_contact_retention",
        "routing_provisioning_request",
    }
)

# M classification includes immutable creation headers as well as updateable rows.
# Session and deficiency state live in their projections, so the runtime cannot UPDATE a header.
INSERT_ONLY_HEADERS = frozenset({"inspection_session", "deficiency"})

# The identity anchors' runtime privileges, exactly (SPEC 17.7 item 1). They are granted on their
# own, not as M tables. The runtime reads its organization row and may change only the
# organization's auto-enrollment setting, which its Administrators turn on or off (SPEC 9.0.0
# TEN-6; issue #365): a column privilege, written "UPDATE(auto_enroll)". It reads, creates and
# updates users; the identity guard keeps a user's identity fixed once set.
IDENTITY_RUNTIME_PRIVILEGES = {
    "organization": frozenset({"SELECT", "UPDATE(auto_enroll)"}),
    "user": frozenset({"SELECT", "INSERT", "UPDATE"}),
}

# M headers also protect id and organization_id, and any creation facts.
IMMUTABLE_HEADERS = {
    "user": ("idp_issuer", "idp_subject"),
    "custom_role": (),
    "inspection_session": ("vehicle_id", "checklist_version_id", "opened_at", "resume_limit_hours"),
    "deficiency": (
        "operation_id",
        "operation_ordinal",
        "reported_at",
        "reporter_id",
        "category_version_id",
        "severity_version_id",
        "summary",
        "description",
        "vehicle_id",
        "item_id",
        "kit_id",
        "compartment_id",
    ),
    "user_preference": ("user_id",),
    "kit_definition": ("key",),
    "item_lock": ("vehicle_id", "item_id"),
    "kit_lock": ("kit_id",),
    "vehicle_lock": ("vehicle_id",),
    "deficiency_lock": ("deficiency_id",),
}


def quote_identifier(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or not value[0].isascii()
        or not value[0].isalpha()
        or not all(c.isascii() and (c.isalnum() or c == "_") for c in value)
    ):
        raise ValueError("unsafe SQL identifier")
    return "`" + value + "`"


def append_only_triggers(table: str) -> tuple[str, str]:
    """Defense-in-depth UPDATE/DELETE rejection for a known A table (agency or routing)."""
    if table not in APPEND_ONLY | ROUTING_APPEND_ONLY:
        raise ValueError("not an append-only table")
    return tuple(
        f"CREATE TRIGGER {quote_identifier('cya_' + table + '_' + suffix)} BEFORE {operation} ON {quote_identifier(table)} FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        for operation, suffix in (("UPDATE", "bu"), ("DELETE", "bd"))
    )


def immutable_header_guard(table: str) -> str:
    """Use MariaDB null-safe equality: NULL-to-value must also be blocked."""
    if table not in IMMUTABLE_HEADERS:
        raise ValueError("header immutability definition missing")
    columns = ("id", "organization_id") + IMMUTABLE_HEADERS[table]
    changes = " OR ".join(
        f"NOT (BINARY OLD.{quote_identifier(c)} <=> BINARY NEW.{quote_identifier(c)})"
        for c in columns
    )
    return (
        f"CREATE TRIGGER {quote_identifier('cya_' + table + '_immutable_bu')} "
        f"BEFORE UPDATE ON {quote_identifier(table)} FOR EACH ROW "
        f"BEGIN IF {changes} THEN SIGNAL SQLSTATE '45000' "
        f"SET MESSAGE_TEXT = 'immutable header fields'; END IF; END"
    )


def validate_manifest(physical_tables: set[str]) -> tuple[set[str], set[str]]:
    """Return (unclassified tables, declared-but-absent tables)."""
    declared = APPEND_ONLY | VERSIONED | MUTABLE
    return physical_tables - declared, declared - physical_tables
