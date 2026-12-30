import re
from dataclasses import FrozenInstanceError
from pathlib import Path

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
            "cya/checks/asset_checks.py": (
                (
                    "CheckRecord.filter",
                    "the checks of assets; the filter leaves out vehicles'",
                ),
                (
                    "CheckRecord.filter",
                    "whether a check was corrected, asked of a query about assets only",
                ),
                (
                    "InspectionSession.filter",
                    "a session about an asset; the filter leaves out vehicles'",
                ),
                (
                    "CheckRecord.create",
                    "the check of an asset",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update after deficiency authorization, avoiding its projection join",
                ),
                (
                    "CheckRecord.create",
                    "the correction of a check of an asset",
                ),
            ),
            "cya/checks/commands.py": (
                (
                    "Deficiency.values_list",
                    "the verified problem, read under its lock and compared with the subject",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update after deficiency authorization, avoiding its projection join",
                ),
                (
                    "CheckRecord.filter",
                    "the chain of a check that the command of its own kind has locked",
                ),
                (
                    "CheckRecord.filter",
                    "the chain of a check that the command of its own kind has locked",
                ),
                (
                    "CheckRecord.get",
                    "the chain of a check that the command of its own kind has locked",
                ),
            ),
            "cya/checks/asset_history.py": (
                (
                    "CheckRecord.filter",
                    "the checks in a report about assets; the filter leaves out vehicles'",
                ),
                (
                    "CheckRecord.filter",
                    "those without a link; the filter leaves out vehicles'",
                ),
                (
                    "Obligation.filter",
                    "what they may have been made for; the filter names the assets",
                ),
            ),
            "cya/checks/asset_links.py": (
                (
                    "CheckRecord.filter",
                    "checks older than their obligation; the filter names the assets",
                ),
                (
                    "CheckRecord.filter",
                    "the checks that count for an obligation; the filter names the asset",
                ),
                (
                    "ObligationSelection.filter",
                    "which obligation of an asset applies; the filter names the asset",
                ),
            ),
            "cya/conditions/asset_uti.py": (
                (
                    "Obligation.filter",
                    "an asset's obligation; the filter leaves out vehicles'",
                ),
                (
                    "CheckRecord.filter",
                    "whether a check of an asset was corrected",
                ),
                (
                    "CheckRecord.filter",
                    "a check of the asset that the obligation is about",
                ),
            ),
            "cya/obligations/asset_due.py": (
                (
                    "ObligationSelection.filter",
                    "which obligations of assets applied; the filter leaves out vehicles'",
                ),
                (
                    "CheckRecord.filter",
                    "the checks linked to them; the filter names the assets",
                ),
                (
                    "Obligation.filter",
                    "the newest due times of assets; the filter names the assets",
                ),
                (
                    "Obligation.filter",
                    "which due times of assets became overdue; the filter names the assets",
                ),
                (
                    "InspectionSession.filter",
                    "a session about an asset; the filter leaves out vehicles'",
                ),
                (
                    "CheckRecord.filter",
                    "the checks of that session; the filter names the asset",
                ),
            ),
            "cya/obligations/asset_obligations.py": (
                (
                    "ObligationSelection.filter",
                    "what applies for an asset; the filter names the asset",
                ),
                (
                    "Obligation.filter",
                    "the rows an asset has; the filter names the asset",
                ),
                (
                    "Obligation.bulk_create",
                    "the new obligations of an asset",
                ),
                (
                    "ObligationSelection.bulk_create",
                    "the new selections of an asset",
                ),
            ),
            "cya/deficiencies/acknowledgement.py": (
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/obligations/asset_history.py": (
                (
                    "CheckRecord.filter",
                    "the checks that count for assets' obligations; the filter names them by id",
                ),
            ),
            "cya/deficiencies/asset_history.py": (
                (
                    "Deficiency.filter",
                    "the problems in a report about assets; the filter leaves out vehicles'",
                ),
            ),
            "cya/deficiencies/closure.py": (
                (
                    "Deficiency.select_related",
                    "read by id after the parent lock settled the kind of problem",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/deficiencies/commands.py": (
                (
                    "Deficiency.filter",
                    "the changed problem's subject determines whether to publish an asset hint",
                ),
                (
                    "Deficiency.select_related",
                    "read by id after the parent lock settled the kind of problem",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/deficiencies/effects.py": (
                (
                    "CheckRecord.filter",
                    "the evidence of one locked problem, which has one subject",
                ),
                (
                    "CheckRecord.filter",
                    "the verifications of one locked problem, which has one subject",
                ),
                (
                    "CheckRecord.filter",
                    "whether one of those verifications was corrected",
                ),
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
            "cya/deficiencies/notices.py": (
                (
                    "Deficiency.only",
                    "read by id within the command that causes the notice",
                ),
                (
                    "DeficiencyProjection.filter",
                    "read by id within the command that causes the notice",
                ),
            ),
            "cya/deficiencies/overdue.py": (
                (
                    "DeficiencyProjection.filter",
                    "one pass is about one kind of problem, which the filter names",
                ),
            ),
            "cya/deficiencies/photo_commands.py": (
                (
                    "Deficiency",
                    "only when the asset route asks",
                ),
                (
                    "DeficiencyProjection",
                    "only when the asset route asks",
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
            "cya/deficiencies/photos_api.py": (
                (
                    "Deficiency.filter",
                    "the asset route asks for problems about assets only",
                ),
                (
                    "DeficiencyProjection.filter",
                    "read by id after the route found the problem of its own kind",
                ),
                (
                    "DeficiencyProjection.filter",
                    "read by id after the route found the problem of its own kind",
                ),
            ),
            "cya/deficiencies/service.py": (
                (
                    "Deficiency",
                    "only when the caller decides by subject",
                ),
                (
                    "DeficiencyProjection",
                    "only when the caller decides by subject",
                ),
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
                (
                    "Deficiency.filter",
                    "the reader of an asset's page asks for problems about assets only",
                ),
            ),
            "cya/deficiencies/subjects.py": (
                (
                    "Deficiency.filter",
                    "tells an asset's problem from a vehicle's for the caller to decide",
                ),
            ),
            "cya/deficiencies/suspension.py": (
                (
                    "Deficiency.get",
                    "read by id after the parent lock settled the kind of problem",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
                (
                    "DeficiencyProjection.filter",
                    "update by id after parent lock, avoiding the projection join",
                ),
            ),
            "cya/inspections/asset_problems.py": (
                (
                    "DeficiencyProjection.filter",
                    "the pages of assets' problems; the filter leaves out vehicles'",
                ),
                (
                    "Deficiency.filter",
                    "the page of an asset's problem; the filter leaves out vehicles'",
                ),
            ),
            "cya/inspections/asset_sessions.py": (
                (
                    "InspectionSession.filter",
                    "the sessions of assets; the filter leaves out vehicles'",
                ),
                (
                    "InspectionSession.create",
                    "the session about an asset",
                ),
            ),
            "cya/inspections/commands.py": (
                (
                    "InspectionSession.filter",
                    "the job ends sessions of both kinds, each under its own lock",
                ),
                (
                    "InspectionSession.filter",
                    "only a session of the kind that the caller is about",
                ),
                (
                    "SessionProjection.filter",
                    "the job offers the kinds whose module the agency has",
                ),
            ),
            "cya/inspections/projections.py": (
                (
                    "CheckRecord.filter",
                    "a session has checks of its own kind only",
                ),
                (
                    "SessionProjection.update_or_create",
                    "rebuild by scoped session id without locking its parent through a join",
                ),
            ),
            "cya/inspections/workflows.py": (
                (
                    "Deficiency",
                    "linked problems of both kinds, only when the caller shows them by policy",
                ),
            ),
            "cya/vehicle_checks/facade.py": (
                (
                    "CheckRecord.filter",
                    "the check an older page of the history starts from, of this asset and item",
                ),
                (
                    "CheckRecord.filter",
                    "one page of the history of an item of this organization's asset",
                ),
                (
                    "CheckRecord.filter",
                    "whether a check on that page was corrected later",
                ),
                (
                    "InspectionSession.filter",
                    "the requesting user's participated sessions for this asset",
                ),
            ),
        }
        found = {}
        # A use without a call, such as `X.all_subjects if asked else X.objects`, counts too.
        pattern = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\.all_subjects\b(?:\.(\w+))?")
        for path in (root / "cya").rglob("*.py"):
            if "tests" in path.parts:
                continue
            matches = tuple(
                f"{model}.{method}" if method else model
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
