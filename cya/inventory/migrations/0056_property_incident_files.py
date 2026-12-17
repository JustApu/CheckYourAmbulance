"""Files on a property incident (SPEC PHO-10, issue #617 part B; MariaDB 11.8).

``property_incident_file`` links an incident to one stored file each (§17.10 FS-2): a photo
re-encoded as a JPEG, or a PDF document kept unaltered. ``property_incident_file_event`` records
a file's removal with its reason. Both are append-only; migration 0057 installs their rules.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_deficiencies", "0011_stored_file_documents"),
        ("cya_inventory", "0055_property_condition_incident_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="PropertyIncidentFile",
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
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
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
                    "incident",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="files",
                        to="cya_inventory.propertyincident",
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
                    "stored_file",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.storedfile",
                    ),
                ),
            ],
            options={
                "db_table": "property_incident_file",
            },
        ),
        migrations.CreateModel(
            name="PropertyIncidentFileEvent",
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
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=10)),
                ("reason", models.TextField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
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
                    "file",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_inventory.propertyincidentfile",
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
                "db_table": "property_incident_file_event",
            },
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfile",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_incident_file_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfile",
            constraint=models.UniqueConstraint(
                fields=("organization", "operation_id"),
                name="property_incident_file_operation",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfile",
            constraint=models.UniqueConstraint(
                fields=("incident", "sequence"), name="property_incident_file_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfile",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)),
                name="property_incident_file_seq",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_incident_fevt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "operation_id"),
                name="property_incident_fevt_operation",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.UniqueConstraint(
                fields=("file", "sequence"), name="property_incident_fevt_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence", 1)), name="property_incident_fevt_seq"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("event_type__in", ("REMOVE",))),
                name="property_incident_fevt_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason__regex", "\\S")),
                name="property_incident_fevt_reason",
            ),
        ),
    ]
