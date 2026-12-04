"""Troubleshooting access for system administrators (SPEC 11.1.0 TEN-8; issue #369). Routing only.

Both tables are append-only, like the routing audit tables (0005, 0006): BEFORE UPDATE and BEFORE
DELETE triggers refuse every change, and verify_audit_schema checks them. An access ends by adding
its routing_troubleshoot_end row. CHECKs bound what an access can cover: the reason's length, an
expiry at most four hours after opening, and scope ids that match the scope kind (none for the
configuration, one user, or 1 to 10 vehicles). Reversing is refused once either table holds a row,
because the rows are the evidence behind the audit events.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

UUID_COLUMNS = {
    "routing_troubleshoot_access": ("id", "administrator_id", "agency_id", "operation_id"),
    "routing_troubleshoot_end": ("id", "access_id"),
}

ACCESS_CHECKS = {
    "reason": "CHAR_LENGTH(reason) BETWEEN 10 AND 500",
    "expiry": "expires_at > opened_at AND expires_at <= opened_at + INTERVAL 4 HOUR",
    "scope_ids": (
        "JSON_TYPE(scope_ids) = 'ARRAY' AND ("
        "(scope_kind = 'CONFIGURATION' AND JSON_LENGTH(scope_ids) = 0)"
        " OR (scope_kind = 'USER' AND JSON_LENGTH(scope_ids) = 1)"
        " OR (scope_kind = 'VEHICLES' AND JSON_LENGTH(scope_ids) BETWEEN 1 AND 10))"
    ),
}

FORWARD = [
    *(
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{table}_{column}_uuid` "
        f"CHECK (BINARY {column} REGEXP '{UUID_PATTERN}')"
        for table, columns in UUID_COLUMNS.items()
        for column in columns
    ),
    *(
        f"ALTER TABLE `routing_troubleshoot_access` ADD CONSTRAINT "
        f"`cya_routing_troubleshoot_access_{name}` CHECK ({condition})"
        for name, condition in ACCESS_CHECKS.items()
    ),
    *(statement for table in UUID_COLUMNS for statement in append_only_triggers(table)),
]
REVERSE = [
    *(
        f"DROP TRIGGER cya_{table}_{suffix}"
        for table in reversed(UUID_COLUMNS)
        for suffix in ("bd", "bu")
    ),
    *(
        f"ALTER TABLE `routing_troubleshoot_access` DROP CONSTRAINT "
        f"`cya_routing_troubleshoot_access_{name}`"
        for name in reversed(ACCESS_CHECKS)
    ),
    *(
        f"ALTER TABLE `{table}` DROP CONSTRAINT `cya_{table}_{column}_uuid`"
        for table, columns in reversed(UUID_COLUMNS.items())
        for column in reversed(columns)
    ),
]


def refuse_reverse_with_rows(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        for table in UUID_COLUMNS:
            cursor.execute(f"SELECT COUNT(*) FROM `{table}`")
            if cursor.fetchone()[0]:
                raise RuntimeError(f"cannot reverse while {table} has rows")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0007_system_administrator"),
    ]

    operations = [
        migrations.CreateModel(
            name="TroubleshootAccess",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_ordered_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "scope_kind",
                    models.CharField(
                        choices=[
                            ("CONFIGURATION", "The agency's configuration"),
                            ("VEHICLES", "Named vehicles"),
                            ("USER", "One user's account"),
                        ],
                        max_length=13,
                    ),
                ),
                ("scope_ids", models.JSONField(default=list)),
                ("reason", models.CharField(max_length=500)),
                ("opened_at", models.DateTimeField()),
                ("expires_at", models.DateTimeField()),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
                (
                    "administrator",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.systemadministrator",
                    ),
                ),
                (
                    "agency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agency",
                    ),
                ),
            ],
            options={
                "db_table": "routing_troubleshoot_access",
            },
        ),
        migrations.CreateModel(
            name="TroubleshootEnd",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_ordered_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("ended_at", models.DateTimeField()),
                (
                    "how",
                    models.CharField(
                        choices=[
                            ("ENDED_BY_ADMINISTRATOR", "Ended by the administrator"),
                            ("EXPIRED", "Expired"),
                        ],
                        max_length=22,
                    ),
                ),
                (
                    "access",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="end",
                        to="cya_routing.troubleshootaccess",
                    ),
                ),
            ],
            options={
                "db_table": "routing_troubleshoot_end",
            },
        ),
        migrations.AddIndex(
            model_name="troubleshootaccess",
            index=models.Index(
                fields=["administrator", "opened_at"], name="routing_troubleshoot_admin"
            ),
        ),
        migrations.AddIndex(
            model_name="troubleshootaccess",
            index=models.Index(fields=["expires_at"], name="routing_troubleshoot_expiry"),
        ),
        migrations.AddConstraint(
            model_name="troubleshootaccess",
            constraint=models.CheckConstraint(
                condition=models.Q(("scope_kind__in", ["CONFIGURATION", "VEHICLES", "USER"])),
                name="routing_troubleshoot_scope_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="troubleshootend",
            constraint=models.CheckConstraint(
                condition=models.Q(("how__in", ["ENDED_BY_ADMINISTRATOR", "EXPIRED"])),
                name="routing_troubleshoot_end_how",
            ),
        ),
        migrations.RunSQL(FORWARD, reverse_sql=REVERSE),
        # Last, so that it runs first when the migration is reversed (see cya_checks 0021).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
