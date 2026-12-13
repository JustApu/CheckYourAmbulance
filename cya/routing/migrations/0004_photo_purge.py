"""Add the routing side of the deficiency photo purge audit (#343)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


def refuse_reverse_with_routing_photo_rows(apps, schema_editor):
    """Keep the cross-restore purge audit marker and archive-deletion receipt."""
    app_config = apps.get_app_config("cya_routing")
    for model_name in ("RoutingPhotoPurge", "RoutingPhotoPurgeArchiveDeletion"):
        model = app_config.get_model(model_name)
        if model.objects.using(schema_editor.connection.alias).exists():
            raise RuntimeError(
                f"cannot reverse photo purge schema while {model._meta.db_table} holds rows"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_core", "0002_database_rules"),
        ("cya_routing", "0003_provisioning_change_actor"),
    ]

    operations = [
        migrations.CreateModel(
            name="RoutingPhotoPurge",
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
                    "file_identifier",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "photo_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("reason", models.CharField(max_length=4000)),
                ("recorded_at", models.DateTimeField()),
                (
                    "agency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agency",
                    ),
                ),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="photo_purge",
                        to="cya_routing.routingauditevent",
                    ),
                ),
            ],
            options={
                "db_table": "routing_photo_purge",
                "constraints": [
                    models.CheckConstraint(
                        condition=(
                            models.Q(id__regex=cya.accounts.fields.UUID_PATTERN)
                            & models.Q(agency_id__regex=cya.accounts.fields.UUID_PATTERN)
                            & models.Q(file_identifier__regex=cya.accounts.fields.UUID_PATTERN)
                            & models.Q(photo_id__regex=cya.accounts.fields.UUID_PATTERN)
                            & models.Q(operation_id__regex=cya.accounts.fields.UUID_PATTERN)
                            & models.Q(audit_event_id__regex=cya.accounts.fields.UUID_PATTERN)
                        ),
                        name="routing_photopurge_ids_uuid",
                    ),
                    models.UniqueConstraint(
                        fields=("agency", "operation_id"),
                        name="routing_photopurge_operation",
                    ),
                    models.UniqueConstraint(
                        fields=("agency", "file_identifier"),
                        name="routing_photopurge_file",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(reason__regex=r"\S"),
                        name="routing_photopurge_reason",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="RoutingPhotoPurgeArchiveDeletion",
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
                ("recorded_at", models.DateTimeField()),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="photo_archive_deletion",
                        to="cya_routing.routingauditevent",
                    ),
                ),
                (
                    "purge",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="archive_deletion",
                        to="cya_routing.routingphotopurge",
                    ),
                ),
            ],
            options={
                "db_table": "routing_photo_purge_archive_deletion",
                "constraints": [
                    models.CheckConstraint(
                        condition=(
                            models.Q(id__regex=cya.accounts.fields.UUID_PATTERN)
                            & models.Q(purge_id__regex=cya.accounts.fields.UUID_PATTERN)
                            & models.Q(audit_event_id__regex=cya.accounts.fields.UUID_PATTERN)
                        ),
                        name="routing_photoarchive_deletion_ids_uuid",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[
                """CREATE TRIGGER `cya_routing_photo_purge_bi` BEFORE INSERT ON `routing_photo_purge`
                FOR EACH ROW BEGIN
                  IF NOT EXISTS (
                    SELECT 1 FROM `routing_audit_event` e
                    WHERE e.id=NEW.audit_event_id AND e.agency_id=NEW.agency_id
                      AND e.action='DEFICIENCY_PHOTO_PURGE'
                      AND e.target_type='stored_file' AND e.target_id=NEW.file_identifier
                      AND e.outcome='SUCCEEDED' AND e.actor_kind='AGENCY_USER'
                      AND e.actor_id IS NOT NULL
                      AND e.recorded_at=NEW.recorded_at
                  ) THEN
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo purge needs its routing audit event';
                  END IF;
                END""",
                """CREATE TRIGGER `cya_routing_photo_purge_archive_deletion_bi`
                BEFORE INSERT ON `routing_photo_purge_archive_deletion` FOR EACH ROW BEGIN
                  IF NOT EXISTS (
                    SELECT 1 FROM `routing_photo_purge` p
                    JOIN `routing_audit_event` e ON e.id=NEW.audit_event_id
                    WHERE p.id=NEW.purge_id AND e.agency_id=p.agency_id
                      AND e.action='DEFICIENCY_PHOTO_ARCHIVE_DELETE'
                      AND e.target_type='stored_file' AND e.target_id=p.file_identifier
                      AND e.outcome='SUCCEEDED'
                      AND e.actor_kind='OPERATOR' AND e.recorded_at=NEW.recorded_at
                  ) THEN
                    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'photo archive deletion needs its routing audit event';
                  END IF;
                END""",
                "CREATE TRIGGER `cya_routing_photo_purge_bu` BEFORE UPDATE ON `routing_photo_purge` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
                "CREATE TRIGGER `cya_routing_photo_purge_bd` BEFORE DELETE ON `routing_photo_purge` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
                "CREATE TRIGGER `cya_routing_photo_purge_archive_deletion_bu` BEFORE UPDATE ON `routing_photo_purge_archive_deletion` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
                "CREATE TRIGGER `cya_routing_photo_purge_archive_deletion_bd` BEFORE DELETE ON `routing_photo_purge_archive_deletion` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
            ],
            reverse_sql=[
                "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_archive_deletion_bd`",
                "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_archive_deletion_bu`",
                "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_bd`",
                "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_bu`",
                "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_archive_deletion_bi`",
                "DROP TRIGGER IF EXISTS `cya_routing_photo_purge_bi`",
            ],
        ),
        migrations.RunPython(
            migrations.RunPython.noop,
            refuse_reverse_with_routing_photo_rows,
        ),
    ]
