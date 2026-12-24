"""The stored-file records every module's evidence uses are an app of their own (issue #720).

`StoredFile`, `StoredFileEvent` and `PhotoPurgeOutbox` moved to `cya.stored_files` with their
tables unchanged. `cya.deficiencies.models` still gives the same classes (issue #737), and
`Evidence` and `MAX_TEXT` are in `cya.core.evidence`.
"""

import ast
import inspect

from django.apps import apps
from django.test import SimpleTestCase

from cya.core import evidence as core_evidence
from cya.deficiencies import models
from cya.operations import models as operations_models
from cya.stored_files import models as stored_file_models

MOVED_MODELS = {
    "StoredFile": "stored_file",
    "StoredFileEvent": "stored_file_event",
    "PhotoPurgeOutbox": "photo_purge_outbox",
}


class StoredFileModelMoveTests(SimpleTestCase):
    def test_the_old_and_new_paths_give_the_same_model_classes(self):
        for name in MOVED_MODELS:
            with self.subTest(name=name):
                self.assertIs(getattr(models, name), getattr(stored_file_models, name))

    def test_the_event_type_constant_is_the_same_object_on_both_paths(self):
        self.assertIs(models.STORED_FILE_EVENT_TYPES, stored_file_models.STORED_FILE_EVENT_TYPES)
        self.assertEqual(
            stored_file_models.STORED_FILE_EVENT_TYPES,
            ("ARCHIVED", "SERVER_COPY_REMOVED", "SERVER_COPY_RESTORED", "PURGED"),
        )

    def test_evidence_and_max_text_are_the_same_objects_on_both_paths(self):
        self.assertIs(operations_models.Evidence, core_evidence.Evidence)
        self.assertIs(operations_models.MAX_TEXT, core_evidence.MAX_TEXT)
        self.assertIs(models.Evidence, core_evidence.Evidence)
        self.assertIs(models.MAX_TEXT, core_evidence.MAX_TEXT)
        self.assertEqual(core_evidence.MAX_TEXT, 4000)
        self.assertTrue(core_evidence.Evidence._meta.abstract)

    def test_the_shared_app_owns_the_unchanged_tables(self):
        for name, table in MOVED_MODELS.items():
            with self.subTest(name=name):
                model = getattr(stored_file_models, name)
                self.assertEqual(model._meta.app_label, "cya_stored_files")
                self.assertEqual(model._meta.db_table, table)
                self.assertIs(apps.get_model("cya_stored_files", name), model)

    def test_the_models_that_stayed_are_still_in_the_deficiency_models(self):
        for name, table in {
            "DeficiencyPhoto": "deficiency_photo",
            "DeficiencyPhotoEvent": "deficiency_photo_event",
            "PhotoPurgeDelivery": "photo_purge_delivery",
        }.items():
            with self.subTest(name=name):
                model = getattr(models, name)
                self.assertEqual(model.__module__, "cya.deficiencies.models")
                self.assertEqual(model._meta.db_table, table)

    def test_the_shared_models_link_to_no_module(self):
        for name in MOVED_MODELS:
            for field in getattr(stored_file_models, name)._meta.get_fields():
                if field.is_relation and not field.auto_created:
                    with self.subTest(model=name, field=field.name):
                        self.assertNotIn(
                            field.related_model._meta.app_label,
                            {"cya_deficiencies", "cya_inventory"},
                        )
        outbox = stored_file_models.PhotoPurgeOutbox
        self.assertIs(outbox._meta.get_field("stored_file").related_model, models.StoredFile)
        for name in ("photo_id", "incident_file_id"):  # cya_module_links adds the foreign keys
            field = outbox._meta.get_field(name)
            self.assertFalse(field.is_relation)
            self.assertTrue(field.null and field.unique)

    def test_the_new_file_imports_neither_the_deficiency_models_nor_a_facade(self):
        tree = ast.parse(inspect.getsource(stored_file_models))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported.add(node.module)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
        self.assertNotIn("cya.deficiencies.models", imported)
        self.assertFalse([name for name in imported if name and name.endswith(".facade")])
