import re
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from cya.checks.models import CheckRecord
from cya.deficiencies.models import Deficiency, DeficiencyProjection
from cya.inspections.models import InspectionSession, SessionProjection
from cya.obligations.models import Obligation, ObligationProjection
from cya.vehicle_checks import facade
from cya.vehicle_checks.subjects import CheckSubject


class CheckSubjectTests(SimpleTestCase):
    def test_subjects_are_immutable_and_keep_the_kind_from_the_trusted_caller(self):
        vehicle_id = "07a1fcad-2710-4dc2-9a2a-45a3579e8301"
        asset_id = "04b27c27-e278-4871-93d7-8b880b21f993"

        vehicle = CheckSubject.vehicle(vehicle_id)
        asset = CheckSubject.asset(asset_id)

        self.assertEqual(facade.vehicle_check_subject(vehicle_id), vehicle)
        self.assertEqual(facade.equipment_check_subject(asset_id), asset)
        with self.assertRaises(FrozenInstanceError):
            vehicle.kind = "asset"

    @patch("cya.authorization.policy.permitted", return_value=True)
    @patch("cya.vehicle_checks.facade.module_is_subscribed", return_value=True)
    def test_vehicle_subject_uses_the_existing_vehicle_policy(self, _subscribed, permitted):
        from cya.core.audit_commands import Actor

        actor = Actor(user=SimpleNamespace(pk="user-id"), roles=("CREW",))
        subject = CheckSubject.vehicle("07a1fcad-2710-4dc2-9a2a-45a3579e8301")
        context = object()

        self.assertTrue(
            facade.check_subject_permitted(
                subject, "record_check", actor, context=context
            )
        )

        permitted.assert_called_once_with(
            "record_check", "user-id", ("CREW",), active=True, context=context
        )

    @patch("cya.vehicle_checks.facade.module_is_subscribed", return_value=True)
    def test_asset_subject_fails_closed_until_equipment_policy_is_registered(self, _subscribed):
        from cya.core.audit_commands import Actor

        actor = Actor(user=SimpleNamespace(pk="user-id"), roles=("CREW",))
        subject = CheckSubject.asset("04b27c27-e278-4871-93d7-8b880b21f993")

        with patch.object(facade, "_equipment_check_policy", None):
            self.assertFalse(facade.check_subject_permitted(subject, "record_check", actor))

    @patch("cya.vehicle_checks.facade.module_is_subscribed", return_value=True)
    def test_asset_subject_delegates_to_the_registered_equipment_policy(self, _subscribed):
        from cya.core.audit_commands import Actor

        actor = Actor(user=SimpleNamespace(pk="user-id"), roles=("CREW",))
        subject = CheckSubject.asset("04b27c27-e278-4871-93d7-8b880b21f993")
        policy = Mock(return_value=True)

        with patch.object(facade, "_equipment_check_policy", policy):
            self.assertTrue(facade.check_subject_permitted(subject, "record_check", actor))

        policy.assert_called_once_with(subject, "record_check", actor, active=True, context=None)

    def test_subject_refuses_malformed_and_noncanonical_ids(self):
        for value in (
            "not-a-uuid",
            "07A1FCAD-2710-4DC2-9A2A-45A3579E8301",
            "x07a1fcad-2710-4dc2-9a2a-45a3579e8301",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                CheckSubject("vehicle", value)

        with self.assertRaises(ValueError):
            CheckSubject("organization", "07a1fcad-2710-4dc2-9a2a-45a3579e8301")

    def test_default_shared_record_managers_hide_asset_rows(self):
        models_and_paths = (
            CheckRecord,
            Deficiency,
            DeficiencyProjection,
            InspectionSession,
            SessionProjection,
            Obligation,
            ObligationProjection,
        )
        for model in models_and_paths:
            with self.subTest(model=model.__name__):
                self.assertRegex(
                    str(model.objects.all().query), r"[`\"]vehicle_id[`\"] IS NOT NULL"
                )
                self.assertNotRegex(
                    str(model.all_subjects.all().query), r"[`\"]vehicle_id[`\"] IS NOT NULL"
                )

    def test_all_subjects_queries_are_explicitly_allowlisted(self):
        root = Path(__file__).resolve().parents[3]
        allowlisted = {
            "cya/checks/commands.py": (
                (
                    "DeficiencyProjection.filter",
                    "update after deficiency authorization, avoiding its projection join",
                ),
            ),
            "cya/deficiencies/acknowledgement.py": (
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/deficiencies/closure.py": (
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/deficiencies/commands.py": (
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/deficiencies/effects.py": (
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/deficiencies/expansion.py": (
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/deficiencies/photo_lifecycle.py": (
                (
                    "DeficiencyProjection.select_for_update",
                    "lock by projection id without re-locking deficiency through a join",
                ),
                (
                    "DeficiencyProjection.filter",
                    "organization-wide retention job must include photos for every check subject",
                ),
                (
                    "DeficiencyProjection.filter",
                    "organization-wide retention job must include photos for every check subject",
                ),
                (
                    "DeficiencyProjection.select_for_update",
                    "lock by projection id without re-locking deficiency through a join",
                ),
                (
                    "DeficiencyProjection.filter",
                    "organization-wide restore job must include photos for every check subject",
                ),
                (
                    "DeficiencyProjection.filter",
                    "organization-wide restore job must include photos for every check subject",
                ),
            ),
            "cya/deficiencies/service.py": (
                (
                    "DeficiencyProjection.create",
                    "create within the authorized deficiency command",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update resolved deficiencies within the current command",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update resolved deficiencies within the current command",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update resolved deficiencies within the current command",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update resolved deficiencies within the current command",
                ),
            ),
            "cya/deficiencies/suspension.py": (
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/inspections/projections.py": (
                (
                    "SessionProjection.update_or_create",
                    "rebuild by scoped session id without locking its parent through a join",
                ),
            ),
        }
        found = {}
        pattern = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\.all_subjects\.(\w+)\b")
        for path in (root / "cya").rglob("*.py"):
            if "tests" in path.parts:
                continue
            matches = tuple(
                f"{model}.{method}"
                for model, method in pattern.findall(path.read_text(encoding="utf-8"))
            )
            if matches:
                found[path.relative_to(root).as_posix()] = matches
        expected = {
            path: tuple(call for call, _reason in entries) for path, entries in allowlisted.items()
        }
        self.assertEqual(found, expected)
        self.assertTrue(
            all(reason.strip() for entries in allowlisted.values() for _, reason in entries)
        )

    def test_shared_models_do_not_bypass_the_default_manager(self):
        root = Path(__file__).resolve().parents[3]
        shared_models = (
            "CheckRecord",
            "Deficiency",
            "DeficiencyProjection",
            "InspectionSession",
            "SessionProjection",
            "Obligation",
            "ObligationProjection",
        )
        model_names = "|".join(shared_models)
        pattern = re.compile(rf"\b(?:{model_names})\s*\.\s*_(?:base|default)_manager\b")
        bypasses = []
        for path in (root / "cya").rglob("*.py"):
            if "tests" in path.parts:
                continue
            if pattern.search(path.read_text(encoding="utf-8")):
                bypasses.append(path.relative_to(root).as_posix())
        self.assertEqual(bypasses, [])
