"""The email notice of an agency's zone change (SPEC 15.1.0 TIME-5 "Notice"; issue #481, part 2).

routing_agency_zone_change_notice records each attempt to email one of the agency's
Administrators that a zone change was recorded or cancelled. The recipient is named only by a
keyed digest of the address, as for the offboarding warnings. The table is append-only like the
other routing audit tables, and only the schema owner writes it (the runtime login gets no
privilege on it): the operator command and the recurring job send the notices.

Reversing is refused while any notice exists.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

NOTICE = "routing_agency_zone_change_notice"
UUID_COLUMNS = ("id", "change_id")

FORWARD = [
    *(
        f"ALTER TABLE `{NOTICE}` ADD CONSTRAINT `cya_{NOTICE}_{column}_uuid` "
        f"CHECK (BINARY `{column}` REGEXP '{UUID_PATTERN}')"
        for column in UUID_COLUMNS
    ),
    *append_only_triggers(NOTICE),
]
REVERSE = [
    *(f"DROP TRIGGER `cya_{NOTICE}_{suffix}`" for suffix in ("bd", "bu")),
    *(
        f"ALTER TABLE `{NOTICE}` DROP CONSTRAINT `cya_{NOTICE}_{column}_uuid`"
        for column in reversed(UUID_COLUMNS)
    ),
]


def refuse_reverse_with_rows(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM `{NOTICE}`")
        if cursor.fetchone()[0]:
            raise RuntimeError("cannot reverse while zone change notices exist")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0020_provisioning_request"),
    ]

    operations = [
        migrations.CreateModel(
            name="AgencyZoneChangeNotice",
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
                    "event",
                    models.CharField(
                        choices=[("RECORDED", "Recorded"), ("CANCELLED", "Cancelled")],
                        max_length=9,
                    ),
                ),
                (
                    "recipient_digest",
                    models.CharField(db_collation="ascii_bin", max_length=64),
                ),
                ("outcome", models.CharField(max_length=16)),
                ("attempted_at", models.DateTimeField()),
                (
                    "change",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agencyzonechange",
                    ),
                ),
            ],
            options={
                "db_table": "routing_agency_zone_change_notice",
                "indexes": [
                    models.Index(fields=["change", "event"], name="routing_zone_notice_change")
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("event__in", ["RECORDED", "CANCELLED"])),
                        name="routing_zone_notice_event",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("recipient_digest__regex", "^[0-9a-f]{64}$")),
                        name="routing_zone_notice_digest",
                    ),
                ],
            },
        ),
        migrations.RunSQL(FORWARD, REVERSE),
        # Last, so that on reverse it runs first and refuses before anything is undone.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
