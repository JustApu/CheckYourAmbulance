"""The routing audit outbox and its delivery records (SPEC 9.0.0 TEN-9; issue #368). Routing only.

Both tables are append-only, like routing_audit_event (0005): BEFORE UPDATE and BEFORE DELETE
triggers refuse every change, and verify_audit_schema checks them on the routing database. An
outbox row names the agency of its event, and only that agency (a BEFORE INSERT trigger), so the
delivery job never copies an event into another agency's log. Reversing is refused once either
table holds a row, because that would delete audit evidence.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN
from tools.audit_enforcement import append_only_triggers

UUID_COLUMNS = {
    "routing_audit_outbox": ("id", "event_id", "agency_id"),
    "routing_audit_delivery": ("id", "outbox_id"),
}

OUTBOX_AGENCY = """CREATE TRIGGER cya_routing_audit_outbox_bi BEFORE INSERT ON routing_audit_outbox
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM routing_audit_event e WHERE e.id = NEW.event_id AND e.agency_id = NEW.agency_id
) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'outbox agency mismatch';
END IF; END"""

FORWARD = [
    *(
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{table}_{column}_uuid` "
        f"CHECK (BINARY {column} REGEXP '{UUID_PATTERN}')"
        for table, columns in UUID_COLUMNS.items()
        for column in columns
    ),
    *(statement for table in UUID_COLUMNS for statement in append_only_triggers(table)),
    OUTBOX_AGENCY,
]
REVERSE = [
    "DROP TRIGGER cya_routing_audit_outbox_bi",
    *(
        f"DROP TRIGGER cya_{table}_{suffix}"
        for table in reversed(UUID_COLUMNS)
        for suffix in ("bd", "bu")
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
    dependencies = [("cya_routing", "0005_routing_audit_event")]

    operations = [
        migrations.CreateModel(
            name="RoutingAuditOutbox",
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
                ("created_at", models.DateTimeField()),
                (
                    "agency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agency",
                    ),
                ),
                (
                    "event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="outbox",
                        to="cya_routing.routingauditevent",
                    ),
                ),
            ],
            options={"db_table": "routing_audit_outbox"},
        ),
        migrations.CreateModel(
            name="RoutingAuditDelivery",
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
                ("delivered_at", models.DateTimeField()),
                (
                    "outbox",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="delivery",
                        to="cya_routing.routingauditoutbox",
                    ),
                ),
            ],
            options={"db_table": "routing_audit_delivery"},
        ),
        migrations.AddIndex(
            model_name="routingauditoutbox",
            index=models.Index(fields=["agency", "id"], name="routing_outbox_agency"),
        ),
        migrations.RunSQL(FORWARD, reverse_sql=REVERSE),
        # Last, so that it runs first when the migration is reversed (see cya_checks 0021).
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
