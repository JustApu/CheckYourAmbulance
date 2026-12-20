"""Stack-independent audit schema enforcement helpers (issue 23 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/23)).

Generated SQL is for a schema-owner migration, never the runtime account.
The runtime's effective grants must be verified against MariaDB itself.
"""

from __future__ import annotations

# The inventory and vehicle checks modules list their own tables (issue #692, #723);
# the registries are plain data, so these helpers stay stack-independent.
from cya.inventory import registry as inventory_registry
from cya.vehicle_checks import registry as vehicle_checks_registry

APPEND_ONLY = (
    frozenset(
        """role_grant item_alias kit_movement session_resume_limit status_request checklist_publication checklist_cutover legacy_checklist_map legacy_version_map legacy_item_def_map legacy_position_map vehicle_item_requirement vehicle_item_requirement_version item_requirement_cutover item_requirement_map vehicle_position_key requirement_binding requirement_version obligation obligation_selection obligation_determination determination_check session_participant session_event roster_snapshot roster_member session_roster_correction odometer_entry engine_hours_entry reading_event odometer_obligation odometer_obligation_link odometer_threshold check_record check_event check_obligation_link shared_satisfaction_rule_member deficiency_affected_item deficiency_place deficiency_requirement_map deficiency_event deficiency_evidence deficiency_link deficiency_age_rule deficiency_acknowledgement_rule deficiency_photo stored_file deficiency_photo_event stored_file_event photo_purge_outbox photo_purge_delivery verification_scope_row check_suspension kit_seal_event seal_event seal_inspection seal_inspection_item seal_inspection_obligation seal_inspection_kit_count seal_inspection_kit_presence seal_inspection_kit_instance seal_inspection_kit_verification kit_assignment_event kit_seal_designation kit_definition_publication position_key kit_instance_definition kit_inspection kit_inspection_item seal_substitution seal_substitution_obligation paper_entry_batch paper_entry_performer paper_entry_kit_version paper_entry_invalidation_event command_receipt audit_event notification_outbox notification_delivery_event notification_requeue notification_read attachment kit_audit_selection kit_audit_exemption custom_role_event custom_role_assignment""".split()
    )
    | inventory_registry.APPEND_ONLY_TABLES
    | vehicle_checks_registry.APPEND_ONLY_TABLES
)
VERSIONED = (
    frozenset(
        """compartment vehicle_system checklist_version checklist_item_def vehicle_override_version vehicle_override_item schedule_rule conditional_rule na_rule shared_satisfaction_rule stocking_deviation deficiency_category deficiency_severity kit_definition_version kit_definition_item checklist_kit_placement kit_audit_program""".split()
    )
    | inventory_registry.VERSIONED_TABLES
    | vehicle_checks_registry.VERSIONED_TABLES
)
MUTABLE = (
    frozenset(
        """organization user user_preference custom_role vehicle kit_instance kit_definition checklist_template item inspection_session deficiency notification_pref notification_policy notification_recipient_rule mail_relay item_lock kit_lock vehicle_lock deficiency_lock session_projection deficiency_projection obligation_projection""".split()
    )
    | inventory_registry.MUTABLE_TABLES
    | vehicle_checks_registry.MUTABLE_TABLES
)
