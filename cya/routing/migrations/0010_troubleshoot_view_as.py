"""View as a user, a form of troubleshooting access (SPEC 12.0.0 TEN-15; issue #415). Routing only.

routing_troubleshoot_access gains the VIEW_AS form and target_roles, the target user's roles at
opening. The email used to open a view-as access is never stored. CHECKs bound the new form: one
target user id, and 1 to 5 role codes for VIEW_AS only. routing_troubleshoot_end gains four ways an
access ends (sign-out, administrator deactivation, target or agency no longer qualifying).

routing_troubleshoot_request records each request made during a view-as access: its route name,
the record ids in its path, method, outcome and instant, never query strings, content or form
values. It is append-only like the other troubleshooting tables (0008): BEFORE UPDATE and BEFORE
DELETE triggers refuse every change, and verify_audit_schema checks them. Reversing is refused once
any row uses what this migration adds.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

ACCESS = "routing_troubleshoot_access"
REQUEST = "routing_troubleshoot_request"
OLD_SCOPE_IDS = (
    "JSON_TYPE(scope_ids) = 'ARRAY' AND ("
    "(scope_kind = 'CONFIGURATION' AND JSON_LENGTH(scope_ids) = 0)"
    " OR (scope_kind = 'USER' AND JSON_LENGTH(scope_ids) = 1)"
    " OR (scope_kind = 'VEHICLES' AND JSON_LENGTH(scope_ids) BETWEEN 1 AND 10))"
)
NEW_SCOPE_IDS = (
    "JSON_TYPE(scope_ids) = 'ARRAY' AND ("
    "(scope_kind = 'CONFIGURATION' AND JSON_LENGTH(scope_ids) = 0)"
    " OR (scope_kind IN ('USER', 'VIEW_AS') AND JSON_LENGTH(scope_ids) = 1)"
    " OR (scope_kind = 'VEHICLES' AND JSON_LENGTH(scope_ids) BETWEEN 1 AND 10))"
)
TARGET_ROLES = (
    "JSON_TYPE(target_roles) = 'ARRAY' AND ("
    "(scope_kind = 'VIEW_AS' AND JSON_LENGTH(target_roles) BETWEEN 1 AND 5)"
    " OR (scope_kind <> 'VIEW_AS' AND JSON_LENGTH(target_roles) = 0))"
)
REQUEST_CHECKS = {
    "route": "BINARY route_name REGEXP '^[A-Za-z0-9_.:-]{1,200}$'",
    "method": "BINARY method REGEXP '^[A-Z]{1,10}$'",
    "outcome": "BINARY outcome REGEXP '^[A-Z][A-Z0-9_]{0,39}$'",
    "path_ids": "JSON_TYPE(path_ids) = 'ARRAY' AND JSON_LENGTH(path_ids) <= 10",
}


def _check(table, name, condition):
    return f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{table}_{name}` CHECK ({condition})"


def _drop(table, name):
    return f"ALTER TABLE `{table}` DROP CONSTRAINT `cya_{table}_{name}`"


FORWARD = [
    _drop(ACCESS, "scope_ids"),
    _check(ACCESS, "scope_ids", NEW_SCOPE_IDS),
    _check(ACCESS, "target_roles", TARGET_ROLES),
    *(
        _check(REQUEST, f"{column}_uuid", f"BINARY {column} REGEXP '{UUID_PATTERN}'")
        for column in ("id", "access_id")
    ),
    *(_check(REQUEST, name, condition) for name, condition in REQUEST_CHECKS.items()),
    *append_only_triggers(REQUEST),
]
REVERSE = [
    f"DROP TRIGGER cya_{REQUEST}_bd",
    f"DROP TRIGGER cya_{REQUEST}_bu",
    *(_drop(REQUEST, name) for name in reversed(REQUEST_CHECKS)),
    *(_drop(REQUEST, f"{column}_uuid") for column in ("access_id", "id")),
    _drop(ACCESS, "target_roles"),
    _drop(ACCESS, "scope_ids"),
    _check(ACCESS, "scope_ids", OLD_SCOPE_IDS),
]


def refuse_reverse_with_rows(apps, schema_editor):
    queries = (
        f"SELECT COUNT(*) FROM `{REQUEST}`",
        f"SELECT COUNT(*) FROM `{ACCESS}` WHERE scope_kind = 'VIEW_AS'",
        "SELECT COUNT(*) FROM `routing_troubleshoot_end`"
        " WHERE how NOT IN ('ENDED_BY_ADMINISTRATOR', 'EXPIRED')",
    )
    with schema_editor.connection.cursor() as cursor:
        for query in queries:
            cursor.execute(query)
            if cursor.fetchone()[0]:
                raise RuntimeError("cannot reverse while rows use view-as troubleshooting access")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0009_agency_domains"),
    ]

    operations = [
        migrations.CreateModel(
            name="TroubleshootRequest",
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
                ("route_name", models.CharField(max_length=200)),
                ("path_ids", models.JSONField(default=list)),
                ("method", models.CharField(max_length=10)),
                ("outcome", models.CharField(max_length=40)),
                ("requested_at", models.DateTimeField()),
            ],
            options={
                "db_table": "routing_troubleshoot_request",
            },
        ),
        migrations.RemoveConstraint(
            model_name="troubleshootaccess",
            name="routing_troubleshoot_scope_kind",
        ),
        migrations.RemoveConstraint(
            model_name="troubleshootend",
            name="routing_troubleshoot_end_how",
        ),
        migrations.AddField(
            model_name="troubleshootaccess",
            name="target_roles",
            field=models.JSONField(default=list),
        ),
        migrations.AlterField(
            model_name="troubleshootaccess",
            name="scope_kind",
            field=models.CharField(
                choices=[
                    ("CONFIGURATION", "The agency's configuration"),
                    ("VEHICLES", "Named vehicles"),
                    ("USER", "One user's account"),
                    ("VIEW_AS", "View as a user"),
                ],
                max_length=13,
            ),
        ),
        migrations.AlterField(
            model_name="troubleshootend",
            name="how",
            field=models.CharField(
                choices=[
                    ("ENDED_BY_ADMINISTRATOR", "Ended by the administrator"),
                    ("EXPIRED", "Expired"),
                    ("SIGNED_OUT", "The administrator signed out"),
                    ("ADMIN_DEACTIVATED", "The administrator was deactivated"),
                    ("TARGET_INELIGIBLE", "The user no longer qualified"),
                    ("AGENCY_INELIGIBLE", "The agency no longer qualified"),
                ],
                max_length=22,
            ),
        ),
        migrations.AddConstraint(
            model_name="troubleshootaccess",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("scope_kind__in", ["CONFIGURATION", "VEHICLES", "USER", "VIEW_AS"])
                ),
                name="routing_troubleshoot_scope_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="troubleshootend",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "how__in",
                        [
                            "ENDED_BY_ADMINISTRATOR",
                            "EXPIRED",
                            "SIGNED_OUT",
                            "ADMIN_DEACTIVATED",
                            "TARGET_INELIGIBLE",
                            "AGENCY_INELIGIBLE",
                        ],
                    )
                ),
                name="routing_troubleshoot_end_how",
            ),
        ),
        migrations.AddField(
            model_name="troubleshootrequest",
            name="access",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_routing.troubleshootaccess",
            ),
        ),
        migrations.AddIndex(
            model_name="troubleshootrequest",
            index=models.Index(fields=["access", "requested_at"], name="routing_troubleshoot_req"),
        ),
        migrations.RunSQL(FORWARD, reverse_sql=REVERSE),
        # Last, so that it runs first when the migration is reversed (see cya_checks 0021).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
