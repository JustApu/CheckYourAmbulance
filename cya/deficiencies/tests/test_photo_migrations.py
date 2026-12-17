"""Photo migration reverse guards run before MariaDB DDL can remove them (#343)."""

from importlib import import_module
from types import SimpleNamespace

from django.db.migrations import RunPython
from django.test import SimpleTestCase

MODEL_NAMES = (
    "StoredFile",
    "DeficiencyPhoto",
    "DeficiencyPhotoEvent",
    "StoredFileEvent",
    "PhotoPurgeOutbox",
    "PhotoPurgeDelivery",
)


class FakeManager:
    def __init__(self, has_rows):
        self.has_rows = has_rows

    def using(self, _alias):
        return self

    def exists(self):
        return self.has_rows


class PhotoMigrationReverseGuardTests(SimpleTestCase):
    def test_nontransactional_photo_migrations_check_rows_before_reverse_ddl(self):
        for name in (
            "cya.deficiencies.migrations.0006_photo_storage_rules",
            "cya.deficiencies.migrations.0007_photo_identity_checks",
        ):
            with self.subTest(migration=name):
                migration = import_module(name)
                guard = migration.Migration.operations[-1]
                self.assertIsInstance(guard, RunPython)
                self.assertIs(guard.reverse_code, migration.refuse_reverse_with_photo_rows)
                self.assertIs(
                    migration.Migration.operations[0].reverse_sql,
                    migration.Migration.operations[0].reverse_sql,
                )

    def test_guard_allows_empty_tables_and_refuses_existing_photo_evidence(self):
        module = import_module("cya.deficiencies.migrations.0006_photo_storage_rules")
        models = {
            name: SimpleNamespace(
                objects=FakeManager(name == "DeficiencyPhoto"),
                _meta=SimpleNamespace(db_table=name.lower()),
            )
            for name in MODEL_NAMES
        }
        apps = SimpleNamespace(
            get_app_config=lambda _label: SimpleNamespace(get_model=models.__getitem__)
        )
        editor = SimpleNamespace(connection=SimpleNamespace(alias="default"))
        with self.assertRaisesRegex(RuntimeError, "deficiencyphoto holds rows"):
            module.refuse_reverse_with_photo_rows(apps, editor)
        models["DeficiencyPhoto"].objects.has_rows = False
        module.refuse_reverse_with_photo_rows(apps, editor)


class IncidentFileOutboxReverseTests(SimpleTestCase):
    def test_the_incident_file_key_takes_its_index_with_it(self):
        # MariaDB keeps a dropped foreign key's index; once the column goes it stays on
        # organization_id under the key's name and the next forward run fails (error 1061).
        module = import_module("cya.deficiencies.migrations.0012_incident_file_purge_outbox")
        (operation,) = [
            op
            for op in module.Migration.operations
            if getattr(op, "sql", None) == module.INCIDENT_FILE_FK
        ]
        self.assertEqual(
            operation.reverse_sql,
            [
                "ALTER TABLE `photo_purge_outbox` DROP FOREIGN KEY `cya_photopurge_fk_03`",
                "DROP INDEX IF EXISTS `cya_photopurge_fk_03` ON `photo_purge_outbox`",
            ],
        )
