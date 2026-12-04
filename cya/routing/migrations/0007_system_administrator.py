"""System-administrator identity invitations and bindings (SPEC TEN-8, issue #366)."""

from django.db import migrations, models

import cya.accounts.fields
from cya.accounts.fields import UUID_PATTERN


def refuse_reverse_with_administrators(apps, schema_editor):
    administrator = apps.get_model("cya_routing", "SystemAdministrator")
    alias = schema_editor.connection.alias
    if administrator.objects.using(alias).exists():
        raise RuntimeError("cannot reverse while system-administrator records exist")


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0006_routing_audit_outbox")]

    operations = [
        migrations.CreateModel(
            name="SystemAdministrator",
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
                    "email",
                    models.EmailField(db_collation="utf8mb4_bin", max_length=254, unique=True),
                ),
                (
                    "issuer",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", max_length=255, null=True
                    ),
                ),
                (
                    "subject",
                    models.CharField(
                        blank=True, db_collation="utf8mb4_bin", max_length=255, null=True
                    ),
                ),
                ("active", models.BooleanField(db_index=True, default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("deactivated_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={"db_table": "routing_system_administrator"},
        ),
        migrations.AddConstraint(
            model_name="systemadministrator",
            constraint=models.UniqueConstraint(
                fields=("issuer", "subject"), name="routing_admin_identity"
            ),
        ),
        migrations.AddConstraint(
            model_name="systemadministrator",
            constraint=models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN), name="routing_admin_id_uuid"
            ),
        ),
        migrations.AddConstraint(
            model_name="systemadministrator",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(issuer__isnull=True, subject__isnull=True)
                    | models.Q(issuer__isnull=False, subject__isnull=False)
                ),
                name="routing_admin_binding_pair",
            ),
        ),
        migrations.AddConstraint(
            model_name="systemadministrator",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(active=True, deactivated_at__isnull=True)
                    | models.Q(active=False, deactivated_at__isnull=False)
                ),
                name="routing_admin_active_timestamp",
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_administrators),
    ]
