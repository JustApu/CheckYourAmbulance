# Initial Inventory location schema (SPEC 10.4, issue #578).
import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_core", "0001_initial"),
    ]
    operations = [
        migrations.CreateModel(
            name="StorageLocation",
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
                ("name", models.CharField(max_length=200)),
                ("kind", models.CharField(default="ORDINARY", max_length=20)),
                ("state", models.CharField(default="ACTIVE", max_length=10)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "parent",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="children",
                        to="cya_inventory.storagelocation",
                    ),
                ),
            ],
            options={
                "db_table": "storage_location",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storage_loc_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "parent", "name"),
                        name="storage_loc_sibling",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            kind__in=("ORDINARY", "QUARANTINE", "IN_TRANSIT")
                        ),
                        name="storage_loc_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(state__in=("ACTIVE", "RETIRED")),
                        name="storage_loc_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(name__regex=r"\S"), name="storage_loc_name"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="StorageLocationEvent",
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
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=12)),
                ("name", models.CharField(max_length=200)),
                (
                    "parent_id_at_time",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("kind", models.CharField(max_length=20)),
                ("state", models.CharField(max_length=10)),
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
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.storagelocation",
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
            ],
            options={
                "db_table": "storage_location_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storage_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("location", "sequence"), name="storage_evt_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(sequence__gte=1), name="storage_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            event_type__in=(
                                "CREATED",
                                "RENAMED",
                                "MOVED",
                                "RETIRED",
                                "RESTORED",
                            )
                        ),
                        name="storage_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            kind__in=("ORDINARY", "QUARANTINE", "IN_TRANSIT")
                        ),
                        name="storage_evt_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(state__in=("ACTIVE", "RETIRED")),
                        name="storage_evt_state",
                    ),
                ],
            },
        ),
    ]
