"""Agency receipt types replace the fixed PURCHASE, DONATION and OTHER values (SPEC 10.8 MOV-1,
AC-50 item 8; issue #668).

Creates ``receipt_type`` and its append-only history ``receipt_type_event``, seeds Purchase,
Donation and Other for every organization already in the database, and points every existing
receipt at the seeded row of its old value. Seeding matches by ``seed_key``, never by name, so it
neither duplicates nor overwrites a row. The seed values are copied here rather than imported: a
migration must keep doing what it did when it was written.

Backfilling rewrites posted receipts too, which ``cya_inv_receipt_bu`` (0023) refuses, so the two
receipt triggers that read the old column are dropped first; ``receipt_type_rules`` (0025)
creates their replacements, which read ``receipt_type_id``. Reversing restores 0023's triggers
exactly, and maps every receipt back to its seeded type's key; ``receipt_type_rules`` refuses to
reverse once an agency has added a type or changed the list.
"""

import importlib
import uuid

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

_receipts = importlib.import_module("cya.inventory.migrations.0023_receipt_rules")

# (seed_key, name, name_key, sort_order), as issue #668 seeds them.
SEEDS = (
    ("PURCHASE", "Purchase", "purchase", 10),
    ("DONATION", "Donation", "donation", 20),
    ("OTHER", "Other", "other", 30),
)

# The receipt triggers that read the old ``receipt_type`` column, as 0023 created them.
OLD_TRIGGERS = ("cya_inv_receipt_bi", "cya_inv_receipt_bu", "cya_inv_receipt_evt_bi")
OLD_TRIGGER_SQL = {
    name: sql
    for name in OLD_TRIGGERS
    for sql in _receipts.SQL
    if sql.startswith(f"CREATE TRIGGER `{name}`")
}
if set(OLD_TRIGGER_SQL) != set(OLD_TRIGGERS):
    raise RuntimeError("receipt triggers of 0023_receipt_rules not found")


def seed_receipt_types(apps, schema_editor):
    """Give every organization the three seeded types it lacks, matched by seed_key."""
    alias = schema_editor.connection.alias
    organization = apps.get_model("cya_accounts", "Organization")
    receipt_type = apps.get_model("cya_inventory", "ReceiptType")
    for organization_id in organization.objects.using(alias).values_list("pk", flat=True):
        rows = receipt_type.objects.using(alias).filter(organization_id=organization_id)
        keys = set(rows.values_list("seed_key", flat=True))
        names = set(rows.values_list("name_key", flat=True))
        receipt_type.objects.using(alias).bulk_create(
            receipt_type(
                id=str(uuid.uuid4()),
                organization_id=organization_id,
                name=name,
                name_key=name_key,
                sort_order=sort_order,
                seed_key=seed_key,
            )
            for seed_key, name, name_key, sort_order in SEEDS
            if seed_key not in keys and name_key not in names
        )


def point_receipts_at_types(apps, schema_editor):
    """Each receipt names its agency's seeded type for its old fixed value."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "UPDATE inventory_receipt r JOIN receipt_type t "
            "ON t.organization_id = r.organization_id AND t.seed_key = r.legacy_receipt_type "
            "SET r.receipt_type_id = t.id"
        )
        cursor.execute("SELECT COUNT(*) FROM inventory_receipt WHERE receipt_type_id IS NULL")
        (missing,) = cursor.fetchone()
    if missing:
        raise RuntimeError(f"{missing} receipts have no seeded receipt type for their old value")


def point_receipts_at_values(apps, schema_editor):
    """Reverse: each receipt takes back its type's fixed value; an added type has none."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) FROM inventory_receipt r JOIN receipt_type t "
            "ON t.id = r.receipt_type_id WHERE t.seed_key IS NULL"
        )
        (added,) = cursor.fetchone()
        if added:
            raise RuntimeError(
                f"cannot reverse receipt types while {added} receipts name an agency-added type"
            )
        cursor.execute(
            "UPDATE inventory_receipt r JOIN receipt_type t ON t.id = r.receipt_type_id "
            "SET r.legacy_receipt_type = t.seed_key"
        )


NOT_NULL_SQL = (
    "ALTER TABLE `inventory_receipt` MODIFY `receipt_type_id` "
    "char(36) CHARACTER SET ascii COLLATE ascii_bin {null}"
)


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_inventory", "0025_property_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReceiptType",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("name_key", models.CharField(db_collation="utf8mb4_bin", max_length=300)),
                ("sort_order", models.PositiveIntegerField(default=0)),
                ("active", models.BooleanField(default=True)),
                ("seed_key", models.CharField(db_collation="utf8mb4_bin", max_length=8, null=True)),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "receipt_type",
            },
        ),
        migrations.CreateModel(
            name="ReceiptTypeEvent",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=11)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "receipt_type",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.receipttype",
                    ),
                ),
            ],
            options={
                "db_table": "receipt_type_event",
            },
        ),
        migrations.AddConstraint(
            model_name="receipttype",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="receipt_type_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttype",
            constraint=models.UniqueConstraint(
                fields=("organization", "name_key"), name="receipt_type_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttype",
            constraint=models.UniqueConstraint(
                fields=("organization", "seed_key"), name="receipt_type_seed"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttype",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="receipt_type_name_text"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttype",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("seed_key__isnull", True),
                    ("seed_key__in", ("PURCHASE", "DONATION", "OTHER")),
                    _connector="OR",
                ),
                name="receipt_type_seed_key",
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttype",
            constraint=models.CheckConstraint(
                condition=models.Q(("sort_order__lte", 1000000)), name="receipt_type_sort_order"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttype",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="receipt_type_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttypeevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="receipt_type_evt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttypeevent",
            constraint=models.UniqueConstraint(
                fields=("receipt_type", "sequence"), name="receipt_type_evt_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttypeevent",
            constraint=models.UniqueConstraint(
                fields=("command",), name="receipt_type_evt_command"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttypeevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)), name="receipt_type_evt_seq_min"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipttypeevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("event_type__in", ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED"))
                ),
                name="receipt_type_evt_type",
            ),
        ),
        # Reversing drops the tables, so the seeded rows need no reverse of their own.
        migrations.RunPython(seed_receipt_types, migrations.RunPython.noop),
        # The old receipt triggers read the old column and would refuse the backfill of posted
        # receipts; 0025 creates their replacements.
        migrations.RunSQL(
            sql=[f"DROP TRIGGER `{name}`" for name in OLD_TRIGGERS],
            reverse_sql=[OLD_TRIGGER_SQL[name] for name in OLD_TRIGGERS],
        ),
        migrations.RemoveConstraint(
            model_name="inventoryreceipt",
            name="inv_receipt_type",
        ),
        migrations.RenameField(
            model_name="inventoryreceipt",
            old_name="receipt_type",
            new_name="legacy_receipt_type",
        ),
        migrations.AddField(
            model_name="inventoryreceipt",
            name="receipt_type",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_inventory.receipttype",
            ),
        ),
        migrations.RunPython(point_receipts_at_types, point_receipts_at_values),
        # Django's AlterField drops and re-adds the foreign key around a MODIFY that loses the
        # column's ascii_bin collation, so MariaDB refuses the rebuilt key (errno 150). Only the
        # nullability changes, so modify the column in place and keep the key.
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=NOT_NULL_SQL.format(null="NOT NULL"),
                    reverse_sql=NOT_NULL_SQL.format(null="NULL"),
                ),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="inventoryreceipt",
                    name="receipt_type",
                    field=models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.receipttype",
                    ),
                ),
            ],
        ),
        migrations.RemoveField(
            model_name="inventoryreceipt",
            name="legacy_receipt_type",
        ),
    ]
