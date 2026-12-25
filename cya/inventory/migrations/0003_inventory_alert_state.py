"""Add inventory alert state tracking for condition notifications (issue #602 part B).

The inventory_alert_state table records the last state notified for each condition type
(stock_below_minimum, stock_above_maximum, expiry_warning, stock_expired, property_audit_due,
property_audit_overdue, count_review). A missing row means the condition was not active (or never
observed); an ACTIVE row records when the condition became active and its digest. An hourly job,
notify_inventory_conditions, monitors the current state of each condition type and sends a
notification only when the state transitions from inactive to active. When the condition clears
(inactive) and reactivates, it sends again. The state table keeps track so no duplicate notices
are sent for the same active condition.

SPEC IRP-1, NOT-6 (issue #602 Part B).
"""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

TABLES = ("inventory_alert_state",)


def forwards(apps, schema_editor):
    # Create the table.
    schema_editor.execute(
        """
        CREATE TABLE `inventory_alert_state` (
            `id` char(22) COLLATE ascii_bin NOT NULL PRIMARY KEY,
            `organization_id` char(22) COLLATE ascii_bin NOT NULL,
            `kind` varchar(20) NOT NULL,
            `subject_key` varchar(64) COLLATE ascii_bin NOT NULL,
            `state` varchar(10) NOT NULL,
            `since` datetime(6) NOT NULL,
            `digest` varchar(64) COLLATE ascii_bin NOT NULL,
            `command_id` char(22) COLLATE ascii_bin NOT NULL,
            `actor_user_id` char(22) COLLATE ascii_bin NOT NULL,
            `actor_roles_at_time` json NOT NULL,
            `actor_custom_roles_at_time` json NOT NULL,
            `recorded_at` datetime(6) NOT NULL,
            CONSTRAINT `inventory_alert_state_key` UNIQUE (`organization_id`, `kind`, `subject_key`),
            CONSTRAINT `inventory_alert_kind` CHECK (`kind` IN ('STOCK_BELOW_MINIMUM', 'STOCK_ABOVE_MAXIMUM', 'EXPIRY_WARNING', 'STOCK_EXPIRED', 'PROPERTY_AUDIT_DUE', 'PROPERTY_AUDIT_OVERDUE', 'COUNT_REVIEW')),
            CONSTRAINT `inventory_alert_state` CHECK (`state` IN ('ACTIVE', 'INACTIVE')),
            CONSTRAINT `inventory_alert_subject_key` CHECK (`subject_key` REGEXP '^[0-9a-f]{64}$'),
            CONSTRAINT `inventory_alert_digest` CHECK (`digest` REGEXP '^[0-9a-f]{64}$'),
            CONSTRAINT `inventory_alert_state_command_org_fk` FOREIGN KEY (`organization_id`, `command_id`) REFERENCES `command_receipt` (`organization_id`, `id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
            CONSTRAINT `inventory_alert_state_actor_org_fk` FOREIGN KEY (`organization_id`, `actor_user_id`) REFERENCES `user` (`organization_id`, `id`) ON DELETE RESTRICT ON UPDATE RESTRICT
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )

    # Sync the audit target guard for the new table.
    SyncAuditTargetGuard(modules=["inventory"], reverse_modules=None).database_forwards(
        "cya_inventory", "0003_inventory_alert_state", schema_editor, apps
    )


def backwards(apps, schema_editor):
    # Drop the guard first (reverse_modules=None means render for the modules whose tables exist).
    SyncAuditTargetGuard(modules=None, reverse_modules=["inventory"]).database_backwards(
        "cya_inventory", "0003_inventory_alert_state", schema_editor, apps
    )

    # Drop the table.
    schema_editor.execute("DROP TABLE `inventory_alert_state`")
