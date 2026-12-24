"""The stored-file tables, moved from cya_deficiencies without a schema change (issue #720)."""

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
            name="StoredFile",
            fields=[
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
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("content_hash", models.CharField(max_length=64)),
                ("kind", models.CharField(default="JPEG", max_length=10)),
                ("size_bytes", models.PositiveBigIntegerField()),
                ("width", models.PositiveIntegerField(blank=True, null=True)),
                ("height", models.PositiveIntegerField(blank=True, null=True)),
            ],
            options={
                "db_table": "stored_file",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storedfile_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("content_hash__regex", "^[0-9a-f]{64}$")),
                        name="storedfile_sha256",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ("JPEG", "PDF"))), name="storedfile_kind"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("size_bytes__gt", 0), ("size_bytes__lte", 20000000)),
                        name="storedfile_size",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("kind", "JPEG"), ("width__gte", 1), ("width__lte", 2048)),
                            models.Q(("kind", "PDF"), ("width__isnull", True)),
                            _connector="OR",
                        ),
                        name="storedfile_width",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("height__gte", 1), ("height__lte", 2048), ("kind", "JPEG")),
                            models.Q(("height__isnull", True), ("kind", "PDF")),
                            _connector="OR",
                        ),
                        name="storedfile_height",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="StoredFileEvent",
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
                        to="cya_stored_files.storedfile",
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
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=30)),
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
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("archive_file_id", models.CharField(max_length=255, null=True)),
            ],
            options={
                "db_table": "stored_file_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="storedfevent_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"), name="storedfevent_org_operation"
                    ),
                    models.UniqueConstraint(
                        fields=("stored_file", "sequence"), name="storedfevent_seq"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="storedfevent_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "ARCHIVED",
                                    "SERVER_COPY_REMOVED",
                                    "SERVER_COPY_RESTORED",
                                    "PURGED",
                                ),
                            )
                        ),
                        name="storedfevent_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("archive_file_id__isnull", False), ("event_type", "ARCHIVED")
                            ),
                            models.Q(
                                ("archive_file_id__isnull", True),
                                (
                                    "event_type__in",
                                    ("SERVER_COPY_REMOVED", "SERVER_COPY_RESTORED", "PURGED"),
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="storedfevent_archive_id",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PhotoPurgeOutbox",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "photo_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True, unique=True
                    ),
                ),
                (
                    "incident_file_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True, unique=True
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
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "request_actor_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "source_operation_id",
                    cya.accounts.fields.IdentityIDField(
                        blank=True, db_collation="ascii_bin", default=None, max_length=36, null=True
                    ),
                ),
                ("reason", models.CharField(max_length=4000)),
                (
                    "actor_user",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("service_identity", models.CharField(blank=True, default="", max_length=200)),
                ("job_key", models.CharField(blank=True, default="", max_length=200)),
            ],
            options={
                "db_table": "photo_purge_outbox",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="photopurgeout_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"), name="photopurgeout_org_operation"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "source_operation_id"),
                        name="photopurgeout_org_source_operation",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")), name="photopurgeout_reason"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("incident_file_id__isnull", True), ("photo_id__isnull", False)
                            ),
                            models.Q(
                                ("incident_file_id__isnull", False), ("photo_id__isnull", True)
                            ),
                            _connector="OR",
                        ),
                        name="photopurgeout_one_owner",
                    ),
                ],
                "indexes": [],
            },
        ),
    ]
