"""Move a database's migration record from the old chain to the reset migrations (issue #501).

The migrations were reset to fresh initial migrations (owner decision, 2026-12-08). A database
migrated through the old chain to its end already has the schema the reset migrations build: the
PR for #501 compared the two. Such a database only needs its record changed: the old chain's
rows in django_migrations are replaced by the reset migrations', in one transaction, and nothing
else is touched. The migrate command does it first (cya.routing.management.commands.migrate),
so "migrate --database routing" and migrate_agencies move each database as they reach it, and
each agency's routing record then lists the reset migrations.

A database whose record stops earlier in the old chain is refused and left as it is: migrate it
with the last release before the reset first. Both lists are frozen here; a migration added after
the reset is never in either, so it is applied normally.
"""

from django.core.management.base import CommandError
from django.db import router, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder

# Every migration of the old chain, as the last release before the reset recorded them.
OLD_CHAIN = {
    "cya_accounts": (
        "0001_initial",
        "0002_identity_guards",
        "0003_unbound_accounts",
        "0004_organization_auto_enroll",
    ),
    "cya_attention": (
        "0001_initial",
        "0002_preference_guards",
    ),
    "cya_authorization": (
        "0001_initial",
        "0002_role_guards",
        "0003_role_crew",
        "0004_role_command_type_guard",
        "0005_role_changes_command_type",
        "0006_user_accounts_create_command_type",
        "0007_recover_administrator_command_type",
    ),
    "cya_checklists": (
        "0001_initial",
        "0002_publication_guards",
        "0003_publication_command_type_guards",
        "0004_compartment_sealable",
        "0005_stable_keys",
        "0006_item_expiration_tracking",
        "0007_position_order_retired",
        "0008_vehicle_checklists",
        "0009_vehicle_checklist_guards",
        "0010_legacy_maps",
        "0011_legacy_map_guards",
        "0012_cutover_publication_guard",
        "0013_item_requirements",
        "0014_item_requirement_guards",
        "0015_item_requirement_publish",
        "0016_item_requirement_duplicate",
    ),
    "cya_checks": (
        "0001_initial",
        "0002_check_guards",
        "0003_check_session",
        "0004_obligation_links",
        "0005_check_conflict_basis",
        "0006_check_corrections",
        "0007_chain_invalidation",
        "0008_determination_check",
        "0009_unable_check_chain_effects",
        "0010_verification_checks",
        "0011_check_vehicle_item_time",
        "0012_kit_content_checks",
        "0013_kit_presence_checks",
        "0014_standalone_kit_presence",
        "0015_link_every_eligible_obligation",
        "0016_check_item_requirement",
        "0017_item_requirement_link_scope",
        "0018_verification_place",
        "0019_check_session_deadline",
        "0020_physical_kit_presence",
        "0021_pin_kit_presence_assignment",
        "0022_paper_checks",
        "0023_paper_invalidation",
        "0024_link_drop_single_column_fks",
        "0025_save_path_ordered_ids",
    ),
    "cya_conditions": (
        "0001_initial",
        "0002_conditions_guards",
        "0003_conditions_receipt_guards",
    ),
    "cya_core": (
        "0001_initial",
        "0002_audit_append_only",
        "0003_auditevent_job_key_auditevent_service_identity",
        "0004_audit_integrity",
        "0005_audit_roles_crew",
        "0006_audit_action_command_type_guard",
        "0007_save_path_ordered_ids",
    ),
    "cya_deficiencies": (
        "0001_initial",
        "0002_deficiency_guards",
        "0003_default_severities",
        "0004_correction_effects",
        "0005_severity_regrade",
        "0006_assignment_deadlines",
        "0007_dependency_and_progress_notes",
        "0008_deadline_extensions",
        "0009_age_rule",
        "0010_escalation_acknowledgement",
        "0011_administrator_closure_reopen",
        "0012_correction_verification_scope",
        "0013_empty_scope_closure",
        "0014_verification_events",
        "0015_verification_reopen",
        "0016_scope_expansion",
        "0017_check_suspension",
        "0018_acknowledgement_maximum_cap",
        "0019_check_suspension_end",
        "0020_kit_content_scope",
        "0021_kit_presence_scope",
        "0022_remove_deficiency_deficiency_org_operation_and_more",
        "0023_seal_deficiency_guards",
        "0024_deficiency_place",
        "0025_deficiency_place_guards",
        "0026_item_requirement_places",
        "0027_item_requirement_place_guards",
        "0028_physical_kit_presence_scope",
        "0029_paper_batch_invalidation",
    ),
    "cya_inspections": (
        "0001_initial",
        "0002_sessionevent_session_event_anchor",
        "0003_session_guards",
        "0004_session_auto_close",
        "0005_auto_close_guards",
        "0006_one_session_per_checklist",
        "0007_session_resume_limit",
    ),
    "cya_kits": (
        "0001_initial",
        "0002_kit_guards",
        "0003_kit_seal_designation",
        "0004_kit_definitions",
        "0005_kit_definition_guards",
        "0006_kit_placements_and_vehicle_kit_lists",
        "0007_kit_placement_and_kit_list_guards",
        "0008_kit_definition_item_id_item",
        "0009_kit_definition_presence_item",
        "0010_kit_presence_item_guards",
        "0011_position_keys",
        "0012_vehicle_import_guards",
        "0013_position_add_guard",
        "0014_vehicle_duplicate_binding_guard",
        "0015_vehicle_position_keys",
        "0016_vehicle_position_key_guards",
        "0017_vehicle_position_key_writers",
        "0018_active_unassigned_kits",
    ),
    "cya_notifications": (
        "0001_initial",
        "0002_notification_guards",
        "0003_recipient_rules",
        "0004_mail_relay",
        "0005_crew_recipient_kinds",
        "0006_notification_requeue",
        "0007_notification_requeue_guards",
        "0008_drop_relay_recipients",
    ),
    "cya_obligations": (
        "0001_initial",
        "0002_obligation_guards",
        "0003_kit_instance_anchor",
        "0004_shared_satisfaction_rule",
        "0005_obligations_command_type_guards",
        "0006_ad_hoc_obligations",
        "0007_window_indexes",
        "0008_obligation_item_grace",
        "0009_obligationprojection",
        "0010_projection_vehicle_lookup",
        "0011_routine_scope_indexes",
        "0012_pin_late_window",
        "0013_late_window_no_default",
        "0014_projection_facts_digest",
        "0015_kit_content_requirements",
        "0016_kit_presence_requirements",
        "0017_vehicle_checklist_assignment_guard",
        "0018_item_requirement_units",
        "0019_item_requirement_unit_guard",
        "0020_physical_kit_presence",
        "0021_zone_change_retirements",
    ),
    "cya_odometer": (
        "0001_initial",
        "0002_odometer_guards",
        "0003_reading_decisions",
        "0004_downstream_anomaly",
        "0005_paper_readings",
        "0006_paper_invalidation",
    ),
    "cya_operations": (
        "0001_initial",
        "0002_status_guards",
        "0003_status_command_type_guards",
        "0004_vehicle_activity",
        "0005_vehicle_activity_guards",
        "0006_vehicle_assignment",
        "0007_vehicle_assignment_guards",
    ),
    "cya_paper": (
        "0001_initial",
        "0002_paper_entry_guards",
        "0003_paper_invalidation",
    ),
    "cya_routing": (
        "0001_initial",
        "0002_agency_maintenance",
        "0003_agency_synthetic",
        "0004_agency_applied_migrations",
        "0005_routing_audit_event",
        "0006_routing_audit_outbox",
        "0007_system_administrator",
        "0008_troubleshoot_access",
        "0009_agency_domains",
        "0010_troubleshoot_view_as",
        "0011_contact_tickets",
        "0012_server_relay",
        "0013_move_designated_relay",
        "0014_order_routing_audit_outbox",
        "0015_agency_offboarding",
        "0016_agency_user_actor",
        "0017_offboarding_drop",
        "0018_agency_station_zone",
        "0019_agency_zone_change",
        "0020_provisioning_request",
        "0021_zone_change_notice",
    ),
    "cya_schedules": (
        "0001_initial",
        "0002_schedule_guards",
        "0003_schedule_command_type_guards",
        "0004_schedule_zone_change_guard",
    ),
    "cya_seals": (
        "0001_initial",
        "0002_evidence_guards",
        "0003_inspection_obligation",
        "0004_inspection_obligation_guards",
        "0005_inspection_count_checks",
        "0006_inspection_count_guards",
        "0007_inspection_item_requirement",
        "0008_item_requirement_link_scope",
        "0009_physical_presence_certification",
        "0010_paper_seal_records",
        "0011_paper_invalidation",
    ),
}

# The reset migrations, which replace the old chain's record.
RESET = {
    "cya_inventory": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_accounts": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_attention": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_authorization": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_checklists": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_checks": (
        "0001_initial",
        "0002_initial",
        "0003_database_rules",
    ),
    "cya_conditions": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_core": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_deficiencies": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_inspections": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_kits": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_notifications": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_obligations": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_odometer": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_operations": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_paper": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_routing": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_schedules": (
        "0001_initial",
        "0002_database_rules",
    ),
    "cya_seals": (
        "0001_initial",
        "0002_database_rules",
    ),
}


def _pairs(table):
    return frozenset((app, name) for app, names in table.items() for name in names)


OLD_PAIRS = _pairs(OLD_CHAIN)
RESET_PAIRS = _pairs(RESET)
# Each app's 0001_initial is in both lists; only the rest of the old chain tells it apart.
OLD_ONLY = OLD_PAIRS - RESET_PAIRS


def refusal(database, applied):
    """Why a database recording these migrations cannot be moved, or None when it can (or has
    nothing to move). `applied` is a set of (app, name) pairs; `database` names it in the text.
    """
    if not applied & OLD_ONLY:
        return None
    missing = sorted(OLD_PAIRS - applied)
    if missing:
        app, name = missing[0]
        return (
            f"{database} records {len(applied & OLD_PAIRS)} of the {len(OLD_PAIRS)} migrations "
            f"before the reset (issue #501); the first missing is {app} {name}. Migrate it to the "
            "end of the old chain with the last release before the reset, then run this "
            "release's migrate again."
        )
    unexpected = sorted(applied - OLD_PAIRS)
    if unexpected:
        app, name = unexpected[0]
        return (
            f"{database} records the migrations before the reset (issue #501) and also "
            f"{len(unexpected)} other(s), first {app} {name}; its record was not changed. "
            "Find out how they were recorded before migrating it again."
        )
    return None


def _live_columns(connection):
    """{table: {column, ...}} for every base table of the connection's database."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT c.TABLE_NAME, c.COLUMN_NAME FROM information_schema.COLUMNS c "
            "JOIN information_schema.TABLES t ON t.TABLE_SCHEMA = c.TABLE_SCHEMA "
            "AND t.TABLE_NAME = c.TABLE_NAME AND t.TABLE_TYPE = 'BASE TABLE' "
            "WHERE c.TABLE_SCHEMA = DATABASE()"
        )
        columns = {}
        for table, column in cursor.fetchall():
            columns.setdefault(table, set()).add(column)
    return columns


def initial_only_mismatch(connection, applied):
    """Why a record of the reset's initial migrations alone cannot be trusted, or None.

    Each app's 0001_initial is named the same in both chains, so a database whose old-chain
    migrate stopped after its initial migrations records exactly what a new database records
    part way through its own migrate. Their tables tell them apart: while any app records its
    initial migration but not its database rules, every table the recorded reset migrations
    build must exist with exactly their columns, or the database is refused.
    """
    pending = {
        app
        for app, name in RESET_PAIRS
        if name == "0001_initial"
        and (app, name) in applied
        and not any(
            a == app and "database_rules" in n and (a, n) in applied for a, n in RESET_PAIRS
        )
    }
    if not pending:
        return None
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    nodes = [pair for pair in sorted(applied & RESET_PAIRS) if pair in loader.graph.nodes]
    state = loader.project_state(nodes, at_end=True)
    live = _live_columns(connection)
    for model in state.apps.get_models(include_auto_created=True):
        meta = model._meta
        if meta.app_label not in pending or not meta.managed or meta.proxy:
            continue
        if not router.allow_migrate_model(connection.alias, model):
            continue
        expected = {field.column for field in meta.local_concrete_fields}
        if live.get(meta.db_table) != expected:
            return (
                f"{connection.settings_dict['NAME']} records the reset's initial migrations without "
                f"their database rules, and its table {meta.db_table} does not match them; it may "
                "be an old-chain database whose migrate stopped after its initial migrations "
                "(issue #501). Its record was not changed. Rebuild it, or restore it and finish the "
                "old chain with the last release before the reset."
            )
    return None


def switch_record(connection, *, dry_run=False):
    """Replace a complete old-chain record with the reset migrations'; return what was done.

    Returns None when the database records nothing of the old chain beyond the initial
    migrations (a new database, or one already switched). Raises CommandError, changing nothing,
    when the record holds only part of the old chain or a migration in neither list, or holds
    initial migrations alone over tables they did not build (initial_only_mismatch). The record
    is read again under a row lock inside the transaction, so two runs at once cannot both
    write it.
    """
    recorder = MigrationRecorder(connection)
    if not recorder.has_table():
        return None
    database = connection.settings_dict["NAME"]
    with transaction.atomic(using=connection.alias):
        applied = set(recorder.migration_qs.select_for_update().values_list("app", "name"))
        if not applied & OLD_ONLY:
            problem = initial_only_mismatch(connection, applied)
            if problem:
                raise CommandError(problem)
            return None
        problem = refusal(database, applied)
        if problem:
            raise CommandError(problem)
        if dry_run:
            return (
                f"{database} records the {len(OLD_PAIRS)} migrations before the reset "
                f"(issue #501); migrate will replace them with the {len(RESET_PAIRS)} reset "
                "migrations and change no schema."
            )
        for app, name in sorted(OLD_ONLY):
            recorder.migration_qs.filter(app=app, name=name).delete()
        for app, name in sorted(RESET_PAIRS - applied):
            recorder.record_applied(app, name)
    return (
        f"{database}: replaced the record of the {len(OLD_PAIRS)} migrations before the reset "
        f"with the {len(RESET_PAIRS)} reset migrations (issue #501); no schema was changed."
    )
