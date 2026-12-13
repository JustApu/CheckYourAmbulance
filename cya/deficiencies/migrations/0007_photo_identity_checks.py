"""Check UUID identity and role-snapshot fields on photo records (#343)."""

from django.db import migrations


def refuse_reverse_with_photo_rows(apps, schema_editor):
    """Protect photo evidence before non-transactional DDL is reversed."""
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


UUID_PATTERN = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
ROLE_CONDITION = (
    "json_type(`actor_roles_at_time`) = 'ARRAY' "
    "AND json_length(`actor_roles_at_time`) <= 4 "
    'AND json_contains(\'["CREW","EMT","SUPERVISOR",'
    '"SUPPLY_OFFICER","ADMINISTRATOR"]\', `actor_roles_at_time`)'
)
UUID_COLUMNS = {
    "stored_file": ("id", "organization_id", "command_id", "actor_user_id"),
    "deficiency_photo": (
        "id",
        "organization_id",
        "command_id",
        "actor_user_id",
        "operation_id",
        "deficiency_id",
        "stored_file_id",
    ),
    "deficiency_photo_event": (
        "id",
        "organization_id",
        "command_id",
        "actor_user_id",
        "operation_id",
        "photo_id",
    ),
    "stored_file_event": (
        "id",
        "organization_id",
        "command_id",
        "actor_user_id",
        "operation_id",
        "stored_file_id",
    ),
    "photo_purge_outbox": (
        "id",
        "organization_id",
        "command_id",
        "actor_user_id",
        "operation_id",
        "request_actor_id",
        "photo_id",
        "stored_file_id",
        "source_operation_id",
    ),
    "photo_purge_delivery": (
        "id",
        "organization_id",
        "command_id",
        "actor_user_id",
        "outbox_id",
    ),
}


def _identifier(name):
    return "`" + name + "`"


FORWARD = []
REVERSE = []
for table, columns in UUID_COLUMNS.items():
    for column in columns:
        if column in {"actor_user_id", "source_operation_id"}:
            # Service-authored rows may have no human actor or source request.
            expression = (
                f"`{column}` IS NULL OR CAST(`{column}` AS CHAR CHARACTER SET BINARY) "
                f"REGEXP '{UUID_PATTERN}'"
            )
        else:
            expression = f"CAST(`{column}` AS CHAR CHARACTER SET BINARY) REGEXP '{UUID_PATTERN}'"
        name = f"cya_{table}_{column}_uuid"
        FORWARD.append(
            f"ALTER TABLE {_identifier(table)} ADD CONSTRAINT {_identifier(name)} "
            f"CHECK ({expression})"
        )
        REVERSE.insert(
            0,
            f"ALTER TABLE {_identifier(table)} DROP CONSTRAINT {_identifier(name)}",
        )

for table in UUID_COLUMNS:
    name = f"cya_{table}_roles"
    FORWARD.append(
        f"ALTER TABLE {_identifier(table)} ADD CONSTRAINT {_identifier(name)} "
        f"CHECK ({ROLE_CONDITION})"
    )
    REVERSE.insert(
        0,
        f"ALTER TABLE {_identifier(table)} DROP CONSTRAINT {_identifier(name)}",
    )


class Migration(migrations.Migration):
    dependencies = [("cya_deficiencies", "0006_photo_storage_rules")]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_photo_rows),
    ]
