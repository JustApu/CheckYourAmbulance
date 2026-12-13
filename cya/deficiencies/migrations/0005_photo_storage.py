"""Create immutable deficiency-photo metadata and purge outbox tables (#343)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


def refuse_reverse_with_photo_rows(apps, schema_editor):
    """Do not roll back the schema while it holds immutable photo evidence."""
    app_config = apps.get_app_config("cya_deficiencies")
    for model_name in (
        "StoredFile",
        "DeficiencyPhoto",
        "DeficiencyPhotoEvent",
        "StoredFileEvent",
        "PhotoPurgeOutbox",
        "PhotoPurgeDelivery",
    ):
        model = app_config.get_model(model_name)
        if model.objects.using(schema_editor.connection.alias).exists():
            raise RuntimeError(
                f"cannot reverse photo storage while {model._meta.db_table} holds rows"
            )


def identity_id(*, primary_key=False, **kwargs):
    field = {
        "db_collation": "ascii_bin",
        "max_length": 36,
        "primary_key": primary_key,
    }
    if primary_key:
        field["default"] = cya.accounts.fields.new_id
        field["editable"] = False
        field["serialize"] = False
    field.update(kwargs)
    return cya.accounts.fields.IdentityIDField(**field)


def evidence_fields(*, restore_service=False):
    fields = [
        (
            "command",
            models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_core.commandreceipt",
            ),
        ),
        ("recorded_at", models.DateTimeField()),
        (
            "actor_user",
            models.ForeignKey(
                null=restore_service,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        ("actor_roles_at_time", models.JSONField(default=list)),
    ]
    if restore_service:
        fields.extend(
            [
                ("service_identity", models.CharField(blank=True, default="", max_length=200)),
                ("job_key", models.CharField(blank=True, default="", max_length=200)),
            ]
        )
    return fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0002_database_rules"),
        ("cya_deficiencies", "0004_category_active"),
    ]

    operations = [
        migrations.CreateModel(
            name="StoredFile",
            fields=[
                ("id", identity_id(primary_key=True)),
                *evidence_fields(),
                (
                    "content_hash",
                    models.CharField(max_length=64),
                ),
                ("kind", models.CharField(default="JPEG", max_length=10)),
                ("size_bytes", models.PositiveBigIntegerField()),
                ("width", models.PositiveIntegerField()),
                ("height", models.PositiveIntegerField()),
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
                "db_table": "stored_file",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storedfile_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(content_hash__regex=r"^[0-9a-f]{64}$"),
                        name="storedfile_sha256",
                    ),
                    models.CheckConstraint(condition=models.Q(kind="JPEG"), name="storedfile_kind"),
                    models.CheckConstraint(
                        condition=models.Q(size_bytes__gt=0, size_bytes__lte=20_000_000),
                        name="storedfile_size",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(width__gte=1, width__lte=2048),
                        name="storedfile_width",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(height__gte=1, height__lte=2048),
                        name="storedfile_height",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyPhoto",
            fields=[
                ("id", identity_id(primary_key=True)),
                *evidence_fields(),
                ("operation_id", identity_id()),
                ("sequence", models.PositiveBigIntegerField()),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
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
                "db_table": "deficiency_photo",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defphoto_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"),
                        name="defphoto_org_operation",
                    ),
                    models.UniqueConstraint(
                        fields=("deficiency", "sequence"), name="defphoto_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(sequence__gte=1), name="defphoto_seq"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyPhotoEvent",
            fields=[
                ("id", identity_id(primary_key=True)),
                *evidence_fields(restore_service=True),
                ("operation_id", identity_id()),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=10)),
                ("reason", models.CharField(max_length=4000)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "photo",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyphoto",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_photo_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="defphotoevent_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"),
                        name="defphotoevent_org_operation",
                    ),
                    models.UniqueConstraint(fields=("photo", "sequence"), name="defphotoevent_seq"),
                    models.CheckConstraint(
                        condition=models.Q(sequence__gte=1),
                        name="defphotoevent_sequence",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(event_type__in=("REMOVE", "PURGE")),
                        name="defphotoevent_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(reason__regex=r"\S"),
                        name="defphotoevent_reason",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="StoredFileEvent",
            fields=[
                ("id", identity_id(primary_key=True)),
                ("operation_id", identity_id()),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=30)),
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("archive_file_id", models.CharField(max_length=255, null=True)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "stored_file",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.storedfile",
                    ),
                ),
            ],
            options={
                "db_table": "stored_file_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storedfevent_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"),
                        name="storedfevent_org_operation",
                    ),
                    models.UniqueConstraint(
                        fields=("stored_file", "sequence"), name="storedfevent_seq"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(sequence__gte=1),
                        name="storedfevent_sequence",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            event_type__in=(
                                "ARCHIVED",
                                "SERVER_COPY_REMOVED",
                                "SERVER_COPY_RESTORED",
                                "PURGED",
                            )
                        ),
                        name="storedfevent_type",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(event_type="ARCHIVED", archive_file_id__isnull=False)
                            | models.Q(
                                event_type__in=(
                                    "SERVER_COPY_REMOVED",
                                    "SERVER_COPY_RESTORED",
                                    "PURGED",
                                ),
                                archive_file_id__isnull=True,
                            )
                        ),
                        name="storedfevent_archive_id",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="PhotoPurgeOutbox",
            fields=[
                ("id", identity_id(primary_key=True)),
                *evidence_fields(restore_service=True),
                ("operation_id", identity_id()),
                ("request_actor_id", identity_id()),
                ("source_operation_id", identity_id(null=True, blank=True, default=None)),
                ("reason", models.CharField(max_length=4000)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "photo",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyphoto",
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
                "db_table": "photo_purge_outbox",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="photopurgeout_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"),
                        name="photopurgeout_org_operation",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "source_operation_id"),
                        name="photopurgeout_org_source_operation",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(reason__regex=r"\S"),
                        name="photopurgeout_reason",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="PhotoPurgeDelivery",
            fields=[
                ("id", identity_id(primary_key=True)),
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "outbox",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.photopurgeoutbox",
                    ),
                ),
            ],
            options={
                "db_table": "photo_purge_delivery",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="photopurgedel_org_id"
                    ),
                ],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_photo_rows),
    ]
