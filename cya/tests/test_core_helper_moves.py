"""The helpers moved into cya.core keep every historical import path (issue #722).

Migrations import `non_blank` and `organization_fk` from cya.checklists.models, and other
modules import the rest from where they began, so each old name must be the very same object
as its new home (`is`, not `==`).
"""

from django.db import models
from django.test import SimpleTestCase

from cya.checklists import models as checklist_models
from cya.checks import api as check_api
from cya.core import admin_pages, csv_safety, fields, json_api
from cya.core.authorizers import authorizer
from cya.deficiencies import api as deficiency_api
from cya.deficiencies.service import DeficiencyError
from cya.kits import admin_pages as kit_admin_pages
from cya.kits import definitions, library_files
from cya.kits import views as kit_views
from cya.operations import api as operations_api
from cya.operations.commands import StatusError


class HistoricalImportPaths(SimpleTestCase):
    def test_field_helpers(self):
        self.assertIs(checklist_models.non_blank, fields.non_blank)
        self.assertIs(checklist_models.organization_fk, fields.organization_fk)

    def test_admin_page_helpers(self):
        for name in (
            "allowed",
            "operation_id_from",
            "new_operation_id",
            "local_effective_at",
            "REUSED",
            "LIST_LIMIT",
            "LOCAL_DATETIME",
        ):
            with self.subTest(name=name):
                self.assertIs(getattr(kit_admin_pages, name), getattr(admin_pages, name))
        self.assertIs(kit_views.UNAVAILABLE, admin_pages.UNAVAILABLE)
        self.assertIs(kit_views._can, admin_pages.can)
        self.assertIs(kit_views._context_ids, admin_pages.context_ids)

    def test_vehicle_helpers_stay_in_kits(self):
        self.assertTrue(callable(kit_admin_pages.vehicle_of))
        self.assertTrue(callable(kit_admin_pages.vehicle_choice))
        self.assertFalse(hasattr(admin_pages, "vehicle_of"))
        self.assertFalse(hasattr(admin_pages, "vehicle_choice"))

    def test_csv_safety(self):
        self.assertIs(library_files._neutralize, csv_safety.neutralize)
        self.assertIs(library_files._unneutralize, csv_safety.unneutralize)

    def test_json_api_helpers(self):
        self.assertIs(check_api.Rejected, json_api.Rejected)
        self.assertIs(check_api._reply, json_api.reply)
        self.assertIs(check_api._read_body, json_api.read_body)
        self.assertIs(check_api.MAX_BODY_BYTES, json_api.MAX_BODY_BYTES)
        self.assertIs(deficiency_api._json_body, json_api.json_body)
        self.assertIs(deficiency_api._run, json_api.run)
        self.assertIs(deficiency_api._stamp, json_api.stamp)
        self.assertIs(operations_api._reader, json_api.reader)

    def test_module_errors_share_the_core_base(self):
        self.assertTrue(issubclass(DeficiencyError, json_api.ApiError))
        self.assertTrue(issubclass(StatusError, json_api.ApiError))
        error = DeficiencyError("A_CODE", "message", status=400, path="field")
        self.assertEqual((error.code, error.status, error.path), ("A_CODE", 400, "field"))
        error = StatusError("message", code="OTHER", status=409, path="p")
        self.assertEqual((error.code, error.status, error.path), ("OTHER", 409, "p"))
        self.assertEqual(str(error), "message")


class AuthorizerWrapper(SimpleTestCase):
    def test_core_authorizer_has_no_default_action(self):
        with self.assertRaises(TypeError):
            authorizer("org", "actor")

    def test_kits_wrapper_defaults_to_its_own_action(self):
        self.assertEqual(definitions.ACTION, "manage_kit_definitions")
        self.assertEqual(
            definitions.authorizer.__defaults__,
            (definitions.ACTION,),
        )


class NonBlankIsAQuery(SimpleTestCase):
    def test_non_blank_is_a_q_so_migrations_serialize_no_function_path(self):
        condition = fields.non_blank("label")
        self.assertIsInstance(condition, models.Q)
        self.assertEqual(condition, models.Q(label__regex=r"\S"))
