"""The stored-file models and the evidence base moved out of their old files (issue #737).

`StoredFile`, `StoredFileEvent`, `PhotoPurgeOutbox` and `STORED_FILE_EVENT_TYPES` moved to
`cya.deficiencies.stored_file_models`, and `Evidence` and `MAX_TEXT` to `cya.core.evidence`. The
old import paths stay for good (migrations and tests use them), so each old name must be the very
same object as the new one, and no schema fact may change: no migration is added.
"""

import ast
import inspect

from django.apps import apps
from django.test import SimpleTestCase

from cya.core import evidence as core_evidence
from cya.deficiencies import models, stored_file_models
from cya.operations import models as operations_models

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

    def test_app_labels_and_table_names_are_unchanged(self):
        for name, table in MOVED_MODELS.items():
            with self.subTest(name=name):
                model = getattr(stored_file_models, name)
                self.assertEqual(model._meta.app_label, "cya_deficiencies")
                self.assertEqual(model._meta.db_table, table)
                self.assertIs(apps.get_model("cya_deficiencies", name), model)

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

    def test_the_purge_outbox_still_points_at_its_owners_and_file(self):
        outbox = stored_file_models.PhotoPurgeOutbox
        self.assertIs(outbox._meta.get_field("photo").related_model, models.DeficiencyPhoto)
        self.assertIs(outbox._meta.get_field("stored_file").related_model, models.StoredFile)
        self.assertEqual(
            outbox._meta.get_field("incident_file").related_model._meta.label,
            "cya_inventory.PropertyIncidentFile",
        )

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
