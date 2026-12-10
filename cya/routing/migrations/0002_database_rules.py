"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: CHECK constraints, triggers, and the default contact-ticket retention
periods. They were copied from a database migrated through the old chain, and a database built from
the new migrations was compared with it (the PR for #501 records the comparison). The SPEC and
design notes cited in the old migrations still describe each rule; their history is in git, before
the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

RETENTION_KEYS = ("DEFAULT", "SPAM", "PRIVACY", "SALES", "SUPPORT", "OTHER")
DEFAULT_MONTHS = 36


def seed_retention(apps, schema_editor):
    """Give every contact-ticket classification the default retention period (36 months)."""
    retention = apps.get_model("cya_routing", "ContactRetention")
    alias = schema_editor.connection.alias
    for key in RETENTION_KEYS:
        retention.objects.using(alias).get_or_create(
            classification=key, defaults={"months": DEFAULT_MONTHS}
        )


# (table, constraint, condition)
CHECKS = [
    (
        "routing_agency",
        "cya_routing_agency_maintenance_operation_uuid",
        "cast(`maintenance_operation` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_domain",
        "cya_routing_agency_domain_agency_id_uuid",
        "cast(`agency_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_domain",
        "cya_routing_agency_domain_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_drop",
        "cya_routing_agency_drop_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_drop",
        "cya_routing_agency_drop_offboarding_id_uuid",
        "cast(`offboarding_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_drop",
        "cya_routing_agency_drop_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_drop_confirmed",
        "cya_routing_agency_drop_confirmed_drop_id_uuid",
        "cast(`drop_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_drop_confirmed",
        "cya_routing_agency_drop_confirmed_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding",
        "cya_routing_agency_offboarding_administrator_id_uuid",
        "cast(`administrator_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding",
        "cya_routing_agency_offboarding_agency_id_uuid",
        "cast(`agency_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding",
        "cya_routing_agency_offboarding_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding",
        "cya_routing_agency_offboarding_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_end",
        "cya_routing_agency_offboarding_end_administrator_id_uuid",
        "cast(`administrator_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_end",
        "cya_routing_agency_offboarding_end_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_end",
        "cya_routing_agency_offboarding_end_offboarding_id_uuid",
        "cast(`offboarding_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_end",
        "cya_routing_agency_offboarding_end_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_notice",
        "cya_routing_agency_offboarding_notice_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_notice",
        "cya_routing_agency_offboarding_notice_offboarding_id_uuid",
        "cast(`offboarding_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_warning",
        "cya_routing_agency_offboarding_warning_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_warning",
        "cya_routing_agency_offboarding_warning_offboarding_id_uuid",
        "cast(`offboarding_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_offboarding_warning",
        "cya_routing_agency_offboarding_warning_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change",
        "cya_routing_agency_zone_change_agency_id_uuid",
        "cast(`agency_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change",
        "cya_routing_agency_zone_change_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change",
        "cya_routing_agency_zone_change_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change_end",
        "cya_routing_agency_zone_change_end_change_id_uuid",
        "cast(`change_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change_end",
        "cya_routing_agency_zone_change_end_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change_end",
        "cya_routing_agency_zone_change_end_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change_notice",
        "cya_routing_agency_zone_change_notice_change_id_uuid",
        "cast(`change_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_agency_zone_change_notice",
        "cya_routing_agency_zone_change_notice_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_delivery",
        "cya_routing_audit_delivery_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_delivery",
        "cya_routing_audit_delivery_outbox_id_uuid",
        "cast(`outbox_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_event",
        "cya_routing_audit_event_actor_id_uuid",
        "`actor_id` is null or cast(`actor_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_event",
        "cya_routing_audit_event_correlation_id_uuid",
        "`correlation_id` is null or cast(`correlation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_event",
        "cya_routing_audit_event_id_uuid",
        "`id` is null or cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_event",
        "cya_routing_audit_event_operation_id_uuid",
        "`operation_id` is null or cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_event",
        "cya_routing_audit_event_target_id_uuid",
        "`target_id` is null or cast(`target_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_outbox",
        "cya_routing_audit_outbox_agency_id_uuid",
        "cast(`agency_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_outbox",
        "cya_routing_audit_outbox_event_id_uuid",
        "cast(`event_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_outbox",
        "cya_routing_audit_outbox_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_undeliverable",
        "cya_routing_audit_undeliverable_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_audit_undeliverable",
        "cya_routing_audit_undeliverable_outbox_id_uuid",
        "cast(`outbox_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_backup_deletion_check",
        "cya_routing_backup_deletion_check_drop_id_uuid",
        "cast(`drop_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_backup_deletion_check",
        "cya_routing_backup_deletion_check_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_backup_deletion_check",
        "cya_routing_backup_deletion_check_receipt_id_uuid",
        "cast(`receipt_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_backup_deletion_receipt",
        "cya_routing_backup_deletion_receipt_drop_id_uuid",
        "cast(`drop_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_backup_deletion_receipt",
        "cya_routing_backup_deletion_receipt_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_backup_deletion_receipt",
        "cya_routing_backup_deletion_receipt_receipt_id_uuid",
        "cast(`receipt_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_administrator_id_uuid",
        "cast(`administrator_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_agency_id_uuid",
        "cast(`agency_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_expiry",
        "`expires_at` > `opened_at` and `expires_at` <= `opened_at` + interval 4 hour",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_operation_id_uuid",
        "cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_reason",
        "char_length(`reason`) between 10 and 500",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_scope_ids",
        "json_type(`scope_ids`) = 'ARRAY' and (`scope_kind` = 'CONFIGURATION' and json_length(`scope_ids`) = 0 or `scope_kind` in ('USER','VIEW_AS') and json_length(`scope_ids`) = 1 or `scope_kind` = 'VEHICLES' and json_length(`scope_ids`) between 1 and 10)",
    ),
    (
        "routing_troubleshoot_access",
        "cya_routing_troubleshoot_access_target_roles",
        "json_type(`target_roles`) = 'ARRAY' and (`scope_kind` = 'VIEW_AS' and json_length(`target_roles`) between 1 and 5 or `scope_kind` <> 'VIEW_AS' and json_length(`target_roles`) = 0)",
    ),
    (
        "routing_troubleshoot_end",
        "cya_routing_troubleshoot_end_access_id_uuid",
        "cast(`access_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_end",
        "cya_routing_troubleshoot_end_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_request",
        "cya_routing_troubleshoot_request_access_id_uuid",
        "cast(`access_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_request",
        "cya_routing_troubleshoot_request_id_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "routing_troubleshoot_request",
        "cya_routing_troubleshoot_request_method",
        "cast(`method` as char charset binary) regexp '^[A-Z]{1,10}$'",
    ),
    (
        "routing_troubleshoot_request",
        "cya_routing_troubleshoot_request_outcome",
        "cast(`outcome` as char charset binary) regexp '^[A-Z][A-Z0-9_]{0,39}$'",
    ),
    (
        "routing_troubleshoot_request",
        "cya_routing_troubleshoot_request_path_ids",
        "json_type(`path_ids`) = 'ARRAY' and json_length(`path_ids`) <= 10",
    ),
    (
        "routing_troubleshoot_request",
        "cya_routing_troubleshoot_request_route",
        "cast(`route_name` as char charset binary) regexp '^[A-Za-z0-9_.:-]{1,200}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_routing_agency_state_bu": r"""CREATE TRIGGER `cya_routing_agency_state_bu` BEFORE UPDATE ON `routing_agency`
FOR EACH ROW
BEGIN
  IF NOT (BINARY OLD.state <=> BINARY NEW.state) THEN
    IF OLD.state = 'CLOSED' THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a closed agency state is final';
    END IF;
    IF NEW.state = 'OFFBOARDING' AND NOT EXISTS (
      SELECT 1 FROM `routing_agency_offboarding` o
      WHERE o.agency_id = NEW.id AND BINARY o.prior_state = BINARY OLD.state
        AND NOT EXISTS (SELECT 1 FROM `routing_agency_offboarding_end` e WHERE e.offboarding_id = o.id)
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'offboarding needs an open offboarding record';
    END IF;
    IF OLD.state = 'OFFBOARDING' AND NEW.state = 'CLOSED' AND NOT EXISTS (
      SELECT 1 FROM `routing_agency_offboarding` o JOIN `routing_agency_offboarding_end` e ON e.offboarding_id = o.id
        JOIN `routing_agency_drop` d ON d.offboarding_id = o.id JOIN `routing_agency_drop_confirmed` c ON c.drop_id = d.id
      WHERE o.agency_id = NEW.id AND e.outcome = 'DROPPED'
        AND NOT EXISTS (
          SELECT 1 FROM `routing_agency_offboarding` l WHERE l.agency_id = NEW.id
            AND (l.started_at > o.started_at OR (l.started_at = o.started_at AND l.id > o.id))
        )
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'closing an offboarding agency needs its drop';
    END IF;
    IF OLD.state = 'OFFBOARDING' AND NEW.state <> 'CLOSED' AND NOT EXISTS (
      SELECT 1 FROM `routing_agency_offboarding` o JOIN `routing_agency_offboarding_end` e ON e.offboarding_id = o.id
      WHERE o.agency_id = NEW.id AND e.outcome = 'CANCELLED'
        AND BINARY o.prior_state = BINARY NEW.state
        AND NOT EXISTS (
          SELECT 1 FROM `routing_agency_offboarding` l WHERE l.agency_id = NEW.id
            AND (l.started_at > o.started_at OR (l.started_at = o.started_at AND l.id > o.id))
        )
        AND NOT EXISTS (SELECT 1 FROM `routing_agency_drop` d WHERE d.offboarding_id = o.id)
        AND NOT EXISTS (
          SELECT 1 FROM `routing_agency_offboarding` p WHERE p.agency_id = NEW.id
            AND NOT EXISTS (SELECT 1 FROM `routing_agency_offboarding_end` q WHERE q.offboarding_id = p.id)
        )
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'leaving offboarding needs a cancellation record';
    END IF;
  END IF;
END""",
    "cya_routing_agency_drop_bd": "CREATE TRIGGER `cya_routing_agency_drop_bd` BEFORE DELETE ON `routing_agency_drop` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_drop_bu": "CREATE TRIGGER `cya_routing_agency_drop_bu` BEFORE UPDATE ON `routing_agency_drop` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_drop_confirmed_bd": "CREATE TRIGGER `cya_routing_agency_drop_confirmed_bd` BEFORE DELETE ON `routing_agency_drop_confirmed` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_drop_confirmed_bu": "CREATE TRIGGER `cya_routing_agency_drop_confirmed_bu` BEFORE UPDATE ON `routing_agency_drop_confirmed` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_ai": r"""CREATE TRIGGER `cya_routing_agency_offboarding_ai` AFTER INSERT ON `routing_agency_offboarding`
FOR EACH ROW
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
        JOIN `routing_audit_outbox` x ON x.event_id = e.id AND x.agency_id = e.agency_id
        JOIN `routing_system_administrator` s ON s.id = e.actor_id
      WHERE e.operation_id = NEW.operation_id AND e.action = 'AGENCY_OFFBOARDING_START'
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'SYSTEM_ADMIN'
        AND e.actor_id = NEW.administrator_id AND s.active
        AND e.target_type = 'agency_offboarding' AND e.target_id = NEW.id
        AND e.agency_id = NEW.agency_id
    ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an offboarding start needs its audit event';
  END IF;
  UPDATE `routing_agency` SET state = 'OFFBOARDING' WHERE id = NEW.agency_id;
END""",
    "cya_routing_agency_offboarding_bd": "CREATE TRIGGER `cya_routing_agency_offboarding_bd` BEFORE DELETE ON `routing_agency_offboarding` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_bu": "CREATE TRIGGER `cya_routing_agency_offboarding_bu` BEFORE UPDATE ON `routing_agency_offboarding` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_end_ai": r"""CREATE TRIGGER `cya_routing_agency_offboarding_end_ai` AFTER INSERT ON `routing_agency_offboarding_end`
FOR EACH ROW
BEGIN
  IF NEW.outcome = 'CANCELLED' THEN
    IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
        JOIN `routing_audit_outbox` x ON x.event_id = e.id AND x.agency_id = e.agency_id
        JOIN `routing_system_administrator` s ON s.id = e.actor_id
      WHERE e.operation_id = NEW.operation_id AND e.action = 'AGENCY_OFFBOARDING_CANCEL'
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'SYSTEM_ADMIN'
        AND e.actor_id = NEW.administrator_id AND s.active
        AND e.target_type = 'agency_offboarding' AND e.target_id = NEW.offboarding_id
        AND e.agency_id = (SELECT o.agency_id FROM `routing_agency_offboarding` o WHERE o.id = NEW.offboarding_id)
    ) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an offboarding cancellation needs its audit event';
    END IF;
    UPDATE `routing_agency` a JOIN `routing_agency_offboarding` o ON o.agency_id = a.id
    SET a.state = o.prior_state
    WHERE o.id = NEW.offboarding_id;
  END IF;
END""",
    "cya_routing_agency_offboarding_end_bd": "CREATE TRIGGER `cya_routing_agency_offboarding_end_bd` BEFORE DELETE ON `routing_agency_offboarding_end` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_end_bi": r"""CREATE TRIGGER `cya_routing_agency_offboarding_end_bi` BEFORE INSERT ON `routing_agency_offboarding_end`
FOR EACH ROW
BEGIN
  IF NEW.outcome = 'CANCELLED' AND EXISTS (
    SELECT 1 FROM `routing_agency_drop` d WHERE d.offboarding_id = NEW.offboarding_id
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the drop has begun; offboarding cannot be cancelled';
  END IF;
  IF NEW.outcome = 'DROPPED' AND NOT EXISTS (
    SELECT 1 FROM `routing_agency_drop` d JOIN `routing_agency_drop_confirmed` c ON c.drop_id = d.id
    WHERE d.offboarding_id = NEW.offboarding_id
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a drop end needs its confirmed drop';
  END IF;
END""",
    "cya_routing_agency_offboarding_end_bu": "CREATE TRIGGER `cya_routing_agency_offboarding_end_bu` BEFORE UPDATE ON `routing_agency_offboarding_end` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_notice_bd": "CREATE TRIGGER `cya_routing_agency_offboarding_notice_bd` BEFORE DELETE ON `routing_agency_offboarding_notice` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_notice_bu": "CREATE TRIGGER `cya_routing_agency_offboarding_notice_bu` BEFORE UPDATE ON `routing_agency_offboarding_notice` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_warning_bd": "CREATE TRIGGER `cya_routing_agency_offboarding_warning_bd` BEFORE DELETE ON `routing_agency_offboarding_warning` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_offboarding_warning_bu": "CREATE TRIGGER `cya_routing_agency_offboarding_warning_bu` BEFORE UPDATE ON `routing_agency_offboarding_warning` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_zone_change_bd": "CREATE TRIGGER `cya_routing_agency_zone_change_bd` BEFORE DELETE ON `routing_agency_zone_change` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_zone_change_bi": r"""CREATE TRIGGER `cya_routing_agency_zone_change_bi` BEFORE INSERT ON `routing_agency_zone_change`
FOR EACH ROW
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
        JOIN `routing_audit_outbox` x ON x.event_id = e.id AND x.agency_id = e.agency_id
      WHERE e.operation_id = NEW.operation_id AND e.action = 'AGENCY_ZONE_CHANGE_RECORDED'
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'OPERATOR'
        AND e.target_type = 'agency_zone_change' AND e.target_id = NEW.id
        AND e.agency_id = NEW.agency_id
    ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a zone change needs its audit event';
  END IF;
  IF EXISTS (
    SELECT 1 FROM `routing_agency_zone_change` c WHERE c.agency_id = NEW.agency_id
      AND NOT EXISTS (SELECT 1 FROM `routing_agency_zone_change_end` e WHERE e.change_id = c.id)
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the agency already has a pending zone change';
  END IF;
END""",
    "cya_routing_agency_zone_change_bu": "CREATE TRIGGER `cya_routing_agency_zone_change_bu` BEFORE UPDATE ON `routing_agency_zone_change` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_zone_change_end_bd": "CREATE TRIGGER `cya_routing_agency_zone_change_end_bd` BEFORE DELETE ON `routing_agency_zone_change_end` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_zone_change_end_bi": r"""CREATE TRIGGER `cya_routing_agency_zone_change_end_bi` BEFORE INSERT ON `routing_agency_zone_change_end`
FOR EACH ROW
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
        JOIN `routing_audit_outbox` x ON x.event_id = e.id AND x.agency_id = e.agency_id
      WHERE e.operation_id = NEW.operation_id AND e.action = CONCAT('AGENCY_ZONE_CHANGE_', NEW.outcome)
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'OPERATOR'
        AND e.target_type = 'agency_zone_change' AND e.target_id = NEW.change_id
        AND e.agency_id = (SELECT c.agency_id FROM `routing_agency_zone_change` c WHERE c.id = NEW.change_id)
    ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a zone change end needs its audit event';
  END IF;
  IF EXISTS (
    SELECT 1 FROM `routing_agency_zone_change` c JOIN `routing_agency` a ON a.id = c.agency_id
    WHERE c.id = NEW.change_id AND a.maintenance_reason = 'ZONE'
      AND a.maintenance_operation = c.operation_id
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the fence is still held for the zone change';
  END IF;
  IF NEW.outcome = 'APPLIED' AND NOT EXISTS (
    SELECT 1 FROM `routing_agency_zone_change` c JOIN `routing_agency` a ON a.id = c.agency_id
    WHERE c.id = NEW.change_id AND BINARY a.station_zone = BINARY c.new_zone
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an applied zone change needs the new zone';
  END IF;
END""",
    "cya_routing_agency_zone_change_end_bu": "CREATE TRIGGER `cya_routing_agency_zone_change_end_bu` BEFORE UPDATE ON `routing_agency_zone_change_end` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_zone_change_notice_bd": "CREATE TRIGGER `cya_routing_agency_zone_change_notice_bd` BEFORE DELETE ON `routing_agency_zone_change_notice` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_agency_zone_change_notice_bu": "CREATE TRIGGER `cya_routing_agency_zone_change_notice_bu` BEFORE UPDATE ON `routing_agency_zone_change_notice` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_delivery_bd": "CREATE TRIGGER `cya_routing_audit_delivery_bd` BEFORE DELETE ON `routing_audit_delivery` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_delivery_bu": "CREATE TRIGGER `cya_routing_audit_delivery_bu` BEFORE UPDATE ON `routing_audit_delivery` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_event_bd": "CREATE TRIGGER `cya_routing_audit_event_bd` BEFORE DELETE ON `routing_audit_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_event_bu": "CREATE TRIGGER `cya_routing_audit_event_bu` BEFORE UPDATE ON `routing_audit_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_outbox_bd": "CREATE TRIGGER `cya_routing_audit_outbox_bd` BEFORE DELETE ON `routing_audit_outbox` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_outbox_bi": r"""CREATE TRIGGER cya_routing_audit_outbox_bi BEFORE INSERT ON routing_audit_outbox
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM routing_audit_event e WHERE e.id = NEW.event_id AND e.agency_id = NEW.agency_id
) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'outbox agency mismatch';
END IF; END""",
    "cya_routing_audit_outbox_bu": "CREATE TRIGGER `cya_routing_audit_outbox_bu` BEFORE UPDATE ON `routing_audit_outbox` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_undeliverable_bd": "CREATE TRIGGER `cya_routing_audit_undeliverable_bd` BEFORE DELETE ON `routing_audit_undeliverable` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_audit_undeliverable_bu": "CREATE TRIGGER `cya_routing_audit_undeliverable_bu` BEFORE UPDATE ON `routing_audit_undeliverable` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_backup_deletion_check_bd": "CREATE TRIGGER `cya_routing_backup_deletion_check_bd` BEFORE DELETE ON `routing_backup_deletion_check` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_backup_deletion_check_bu": "CREATE TRIGGER `cya_routing_backup_deletion_check_bu` BEFORE UPDATE ON `routing_backup_deletion_check` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_backup_deletion_receipt_bd": "CREATE TRIGGER `cya_routing_backup_deletion_receipt_bd` BEFORE DELETE ON `routing_backup_deletion_receipt` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_backup_deletion_receipt_bu": "CREATE TRIGGER `cya_routing_backup_deletion_receipt_bu` BEFORE UPDATE ON `routing_backup_deletion_receipt` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_provisioning_approval_bd": "CREATE TRIGGER `cya_routing_provisioning_approval_bd` BEFORE DELETE ON `routing_provisioning_approval` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_provisioning_approval_bi": r"""CREATE TRIGGER `cya_routing_provisioning_approval_bi` BEFORE INSERT
ON `routing_provisioning_approval` FOR EACH ROW
BEGIN
  IF NOT EXISTS (SELECT 1 FROM `routing_provisioning_request` r WHERE r.id = NEW.request_id AND r.state = 'QUEUED') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a queued provisioning request is approved';
  END IF;
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.operation_id = NEW.operation_id
        AND e.target_type = 'provisioning_request' AND e.target_id = NEW.request_id
        AND e.agency_id IS NULL AND e.action = 'PROVISIONING_REQUEST_APPROVE'
        AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'OPERATOR') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning approval needs its audit event';
  END IF;
END""",
    "cya_routing_provisioning_approval_bu": "CREATE TRIGGER `cya_routing_provisioning_approval_bu` BEFORE UPDATE ON `routing_provisioning_approval` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_provisioning_job_change_bd": "CREATE TRIGGER `cya_routing_provisioning_job_change_bd` BEFORE DELETE ON `routing_provisioning_job_change` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_provisioning_job_change_bi": r"""CREATE TRIGGER `cya_routing_provisioning_job_change_bi` BEFORE INSERT
ON `routing_provisioning_job_change` FOR EACH ROW
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.operation_id = NEW.operation_id
        AND e.target_type = 'provisioning_request' AND e.target_id = NEW.request_id
        AND e.agency_id IS NULL AND e.actor_kind = 'OPERATOR'
        AND e.action IN ('PROVISIONING_REQUEST_START', 'PROVISIONING_REQUEST_FINISH')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning job change needs its audit event';
  END IF;
END""",
    "cya_routing_provisioning_job_change_bu": "CREATE TRIGGER `cya_routing_provisioning_job_change_bu` BEFORE UPDATE ON `routing_provisioning_job_change` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_provisioning_request_bd": "CREATE TRIGGER `cya_routing_provisioning_request_bd` BEFORE DELETE ON `routing_provisioning_request` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request is never deleted'",
    "cya_routing_provisioning_request_bi": r"""CREATE TRIGGER `cya_routing_provisioning_request_bi` BEFORE INSERT ON `routing_provisioning_request`
FOR EACH ROW
BEGIN
  IF NOT (NEW.state = 'QUEUED' AND NEW.runtime_host = '' AND NEW.reason = ''
          AND BINARY NEW.change_operation_id = BINARY NEW.operation_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request starts queued';
  END IF;
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.operation_id = NEW.operation_id
        AND e.target_type = 'provisioning_request' AND e.target_id = NEW.id
        AND e.agency_id IS NULL AND e.action = 'PROVISIONING_REQUEST_SUBMIT' AND e.outcome = 'SUCCEEDED' AND e.actor_kind = 'SYSTEM_ADMIN' AND e.actor_id = NEW.requested_by_id AND EXISTS (SELECT 1 FROM `routing_system_administrator` s WHERE s.id = e.actor_id AND s.active)
    ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request needs its audit event';
  END IF;
END""",
    "cya_routing_provisioning_request_bu": r"""CREATE TRIGGER `cya_routing_provisioning_request_bu` BEFORE UPDATE ON `routing_provisioning_request`
FOR EACH ROW
BEGIN
  IF NOT (BINARY OLD.`id` <=> BINARY NEW.`id`) OR NOT (BINARY OLD.`operation_id` <=> BINARY NEW.`operation_id`) OR NOT (BINARY OLD.`agency_id` <=> BINARY NEW.`agency_id`) OR NOT (BINARY OLD.`name` <=> BINARY NEW.`name`) OR NOT (BINARY OLD.`time_zone` <=> BINARY NEW.`time_zone`) OR NOT (BINARY OLD.`admin_email` <=> BINARY NEW.`admin_email`) OR NOT (BINARY OLD.`synthetic` <=> BINARY NEW.`synthetic`) OR NOT (BINARY OLD.`requested_by_id` <=> BINARY NEW.`requested_by_id`) OR NOT (BINARY OLD.`requested_at` <=> BINARY NEW.`requested_at`) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request is fixed once made';
  END IF;
  IF NOT ((OLD.state = 'QUEUED' AND NEW.state = 'RUNNING') OR (OLD.state = 'QUEUED' AND NEW.state = 'CANCELLED') OR (OLD.state = 'RUNNING' AND NEW.state = 'DONE') OR (OLD.state = 'RUNNING' AND NEW.state = 'REFUSED') OR (OLD.state = 'RUNNING' AND NEW.state = 'FAILED') OR (OLD.state = 'RUNNING' AND NEW.state = 'NEEDS_OPERATOR') OR (OLD.state = 'FAILED' AND NEW.state = 'QUEUED') OR (OLD.state = 'NEEDS_OPERATOR' AND NEW.state = 'FAILED')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'not an allowed provisioning request transition';
  END IF;
  IF OLD.state = 'QUEUED' AND NEW.state = 'RUNNING' AND NOT EXISTS (
      SELECT 1 FROM `routing_provisioning_approval` a WHERE a.request_id = NEW.id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request runs only once approved';
  END IF;
  IF NOT (BINARY OLD.runtime_host <=> BINARY NEW.runtime_host)
     AND NOT (OLD.state = 'QUEUED' AND NEW.state = 'RUNNING') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the runtime host is set only when a run starts';
  END IF;
  IF BINARY OLD.change_operation_id = BINARY NEW.change_operation_id OR NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.operation_id = NEW.change_operation_id
        AND e.target_type = 'provisioning_request' AND e.target_id = NEW.id
        AND e.agency_id IS NULL AND e.recorded_at >= OLD.state_changed_at AND (((OLD.state = 'QUEUED' AND NEW.state = 'CANCELLED' AND e.action = 'PROVISIONING_REQUEST_CANCEL' AND e.outcome = 'SUCCEEDED') OR (OLD.state = 'FAILED' AND NEW.state = 'QUEUED' AND e.action = 'PROVISIONING_REQUEST_RETRY' AND e.outcome = 'SUCCEEDED')) AND e.actor_kind = 'SYSTEM_ADMIN' AND e.actor_id = e.actor_id AND EXISTS (SELECT 1 FROM `routing_system_administrator` s WHERE s.id = e.actor_id AND s.active) OR (e.actor_kind = 'OPERATOR' AND e.outcome = NEW.state AND ((OLD.state = 'QUEUED' AND NEW.state = 'RUNNING' AND e.action = 'PROVISIONING_REQUEST_START') OR (OLD.state = 'RUNNING' AND NEW.state = 'DONE' AND e.action = 'PROVISIONING_REQUEST_FINISH') OR (OLD.state = 'RUNNING' AND NEW.state = 'REFUSED' AND e.action = 'PROVISIONING_REQUEST_FINISH') OR (OLD.state = 'RUNNING' AND NEW.state = 'FAILED' AND e.action = 'PROVISIONING_REQUEST_FINISH') OR (OLD.state = 'RUNNING' AND NEW.state = 'NEEDS_OPERATOR' AND e.action = 'PROVISIONING_REQUEST_FINISH') OR (OLD.state = 'NEEDS_OPERATOR' AND NEW.state = 'FAILED' AND e.action = 'PROVISIONING_REQUEST_FINISH')) AND EXISTS (SELECT 1 FROM `routing_provisioning_job_change` j WHERE j.operation_id = NEW.change_operation_id AND j.request_id = NEW.id)))
    ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a provisioning request change needs its audit event';
  END IF;
END""",
    "cya_routing_troubleshoot_access_bd": "CREATE TRIGGER `cya_routing_troubleshoot_access_bd` BEFORE DELETE ON `routing_troubleshoot_access` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_troubleshoot_access_bu": "CREATE TRIGGER `cya_routing_troubleshoot_access_bu` BEFORE UPDATE ON `routing_troubleshoot_access` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_troubleshoot_end_bd": "CREATE TRIGGER `cya_routing_troubleshoot_end_bd` BEFORE DELETE ON `routing_troubleshoot_end` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_troubleshoot_end_bu": "CREATE TRIGGER `cya_routing_troubleshoot_end_bu` BEFORE UPDATE ON `routing_troubleshoot_end` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_troubleshoot_request_bd": "CREATE TRIGGER `cya_routing_troubleshoot_request_bd` BEFORE DELETE ON `routing_troubleshoot_request` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_routing_troubleshoot_request_bu": "CREATE TRIGGER `cya_routing_troubleshoot_request_bu` BEFORE UPDATE ON `routing_troubleshoot_request` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_routing's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_routing").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_routing while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for table, name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`"
                for table, name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(seed_retention, migrations.RunPython.noop),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
