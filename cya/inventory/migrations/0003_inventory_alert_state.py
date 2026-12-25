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

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_authorization", "0004_custom_roles"),
        ("cya_core", "0001_initial"),
        ("cya_inventory", "0002_database_rules_reset"),
    ]

    operations = [
        migrations.CreateModel(
            name="InventoryAlertState",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("kind", models.CharField(max_length=20)),
                ("subject_key", models.CharField(max_length=64, db_collation="ascii_bin")),
                ("state", models.CharField(max_length=10)),
                ("since", models.DateTimeField()),
                (
                    "digest",
                    models.CharField(
                        db_collation="ascii_bin",
                        default="",
                        max_length=64,
                        blank=True,
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "inventory_alert_state",
                "constraints": [
                    models.UniqueConstraint(
                        fields=["organization", "kind", "subject_key"],
                        name="inventory_alert_state_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            kind__in=[
                                "STOCK_BELOW_MINIMUM",
                                "STOCK_ABOVE_MAXIMUM",
                                "EXPIRY_WARNING",
                                "STOCK_EXPIRED",
                                "PROPERTY_AUDIT_DUE",
                                "PROPERTY_AUDIT_OVERDUE",
                                "COUNT_REVIEW",
                            ]
                        ),
                        name="inventory_alert_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(state__in=("ACTIVE", "INACTIVE")),
                        name="inventory_alert_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(subject_key__regex="^[0-9a-f]{64}$"),
                        name="inventory_alert_subject_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(digest__regex="^[0-9a-f]{64}$") | models.Q(digest=""),
                        name="inventory_alert_digest",
                    ),
                ],
            },
        ),
    ]
