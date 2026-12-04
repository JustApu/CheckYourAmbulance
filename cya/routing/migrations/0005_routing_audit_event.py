"""The routing audit log (SPEC 9.0.0 TEN-9; issue #368). Routing database only.

routing_audit_event is append-only: BEFORE UPDATE and BEFORE DELETE triggers refuse every change,
as for an agency's append-only tables (cya_core 0002), and verify_audit_schema checks them on the
routing database. Its id, operation and correlation columns hold canonical UUIDs. Reversing it is
refused once any event exists, because that would delete audit evidence.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

TABLE = "routing_audit_event"
UUID_COLUMNS = ("id", "operation_id", "correlation_id", "actor_id", "target_id")

FORWARD = [
    *(
        f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_{TABLE}_{column}_uuid` "
        f"CHECK ({column} IS NULL OR BINARY {column} REGEXP '{UUID_PATTERN}')"
        for column in UUID_COLUMNS
    ),
    *append_only_triggers(TABLE),
]
REVERSE = [
    *(f"DROP TRIGGER cya_{TABLE}_{suffix}" for suffix in ("bd", "bu")),
    *(
        f"ALTER TABLE `{TABLE}` DROP CONSTRAINT `cya_{TABLE}_{column}_uuid`"
        for column in reversed(UUID_COLUMNS)
    ),
]


def refuse_reverse_with_events(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM `{TABLE}`")
        if cursor.fetchone()[0]:
            raise RuntimeError("cannot reverse while routing audit events exist")


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0004_agency_applied_migrations")]

    operations = [
        migrations.CreateModel(
            name="RoutingAuditEvent",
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
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("request_digest", models.CharField(db_collation="ascii_bin", max_length=64)),
                ("recorded_at", models.DateTimeField()),
                (
                    "correlation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "actor_kind",
                    models.CharField(
                        choices=[
                            ("SYSTEM_ADMIN", "System administrator"),
                            ("OPERATOR", "Operator command"),
                            ("ANONYMOUS", "Anonymous"),
                        ],
                        max_length=12,
                    ),
                ),
                (
                    "actor_id",
                    cya.accounts.fields.IdentityIDField(
                        blank=True, db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("actor_label", models.CharField(blank=True, default="", max_length=200)),
                ("action", models.CharField(max_length=100)),
                ("target_type", models.CharField(blank=True, max_length=100, null=True)),
                (
                    "target_id",
                    cya.accounts.fields.IdentityIDField(
                        blank=True, db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("outcome", models.CharField(max_length=30)),
                ("reason_code", models.CharField(blank=True, max_length=100, null=True)),
                ("prior_snapshot", models.JSONField(blank=True, null=True)),
                ("new_snapshot", models.JSONField(blank=True, null=True)),
                (
                    "agency",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agency",
                    ),
                ),
            ],
            options={
                "db_table": "routing_audit_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("operation_id",), name="routing_audit_operation"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("actor_kind__in", ["SYSTEM_ADMIN", "OPERATOR", "ANONYMOUS"])
                        ),
                        name="routing_audit_actor_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("actor_id__isnull", False), ("actor_kind", "SYSTEM_ADMIN")),
                            models.Q(
                                models.Q(("actor_kind", "SYSTEM_ADMIN"), _negated=True),
                                ("actor_id__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="routing_audit_actor_id",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("request_digest__regex", "^[0-9a-f]{64}$")),
                        name="routing_audit_request_digest",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("target_id__isnull", True), ("target_type__isnull", True)),
                            models.Q(("target_id__isnull", False), ("target_type__isnull", False)),
                            _connector="OR",
                        ),
                        name="routing_audit_target",
                    ),
                ],
            },
        ),
        migrations.RunSQL(FORWARD, reverse_sql=REVERSE),
        # Last, so that it runs first when the migration is reversed (see cya_checks 0021).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_events),
    ]
