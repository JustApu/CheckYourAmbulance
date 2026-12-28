"""Files of maintenance work and what happened to them (SPEC 19.0.0 PHO-11, issue #809)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_maintenance", "0008_work_cost_rules"),
        ("cya_stored_files", "0003_maintenance_file_owner"),
    ]

    operations = [
        migrations.CreateModel(
            name="MaintenanceFile",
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
                ("sequence", models.PositiveIntegerField()),
                ("invoice", models.BooleanField()),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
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
                    "draft",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="files",
                        to="cya_maintenance.maintenanceworkdraft",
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
                        to="cya_stored_files.storedfile",
                    ),
                ),
                (
                    "work",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="files",
                        to="cya_maintenance.maintenancework",
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_file",
            },
        ),
        migrations.CreateModel(
            name="MaintenanceFileEvent",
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
                ("sequence", models.PositiveIntegerField()),
                ("event_type", models.CharField(max_length=11)),
                ("reason", models.CharField(default="", max_length=4000)),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("service_identity", models.CharField(default="", max_length=200)),
                ("job_key", models.CharField(default="", max_length=200)),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        null=True,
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
                        to="cya_maintenance.maintenancefile",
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
                "db_table": "maintenance_file_event",
            },
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_file_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.UniqueConstraint(
                fields=("organization", "operation_id"), name="maint_file_operation"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.UniqueConstraint(
                fields=("draft", "sequence"), name="maint_file_draft_seq"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.UniqueConstraint(
                fields=("work", "sequence"), name="maint_file_work_seq"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)), name="maint_file_seq"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("draft__isnull", False), ("work__isnull", True)),
                    models.Q(("draft__isnull", True), ("work__isnull", False)),
                    _connector="OR",
                ),
                name="maint_file_one_owner",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefileevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_file_e_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefileevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "operation_id"), name="maint_file_e_operation"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefileevent",
            constraint=models.UniqueConstraint(
                fields=("file", "sequence"), name="maint_file_e_seq"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefileevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("event_type__in", ("INVOICE", "NOT_INVOICE")), ("reason", "")),
                    models.Q(("event_type__in", ("REMOVE", "PURGE")), ("reason__regex", "\\S")),
                    _connector="OR",
                ),
                name="maint_file_e_type",
            ),
        ),
    ]
