"""Contract reports consume only the module-scoped MCO-6 projection (issue #813)."""

import sys
from datetime import date
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from django.http import QueryDict
from django.test import SimpleTestCase

from cya.maintenance import contract_file_pages, contract_forms, reports, work_pages
from cya.maintenance.contracts import KEEP, ContractRefused
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.routing.registries import REGISTRIES


class ContractReportProjectionTests(SimpleTestCase):
    def test_contract_routes_are_registered_by_read_and_write_surface(self):
        registries = dict(REGISTRIES)
        for key, prefix in (
            ("vehicle_maintenance", "vehicle-maintenance"),
            ("equipment_maintenance", "equipment-maintenance"),
        ):
            registry = registries[key]
            with self.subTest(module=prefix):
                self.assertIn(f"{prefix}-contract", registry.PAGES)
                self.assertIn(f"{prefix}-contracts", registry.PAGES)
                self.assertIn(f"{prefix}-contract-history", registry.PAGES)
                self.assertIn(f"{prefix}-contract-new", registry.PAGES)
                self.assertIn(f"{prefix}-contract-file", registry.FILE)
                self.assertIn(f"{prefix}-contract-file", registry.READABLE_WHILE_OFFBOARDING)
                self.assertNotIn(f"{prefix}-contract-file", registry.VIEW_AS_READABLE)
                for name in (
                    f"{prefix}-contract-change",
                    f"{prefix}-contract-file-add",
                    f"{prefix}-contract-file-change",
                ):
                    self.assertIn(name, registry.POSTED)
                    self.assertNotIn(name, registry.PAGES)
                    self.assertNotIn(name, registry.VIEW_AS_READABLE)
                    self.assertNotIn(name, registry.READABLE_WHILE_OFFBOARDING)
                self.assertNotIn(f"{prefix}-contract-file", registry.PAGES)

    def test_renewal_and_term_updates_keep_costs_the_view_cannot_show(self):
        post = QueryDict("start_on=2026-02-01&end_on=&cost=999999")

        with self.assertRaises(ContractRefused) as renewal:
            contract_forms.renewal_values(post, costs_allowed=False)
        self.assertEqual(renewal.exception.reason_code, "INVALID_COST")

        post = QueryDict("start_on=2026-02-01&end_on=")
        renewed = contract_forms.renewal_values(post, costs_allowed=False)
        revised = contract_forms.term_values(
            post,
            costs_allowed=False,
            number=1,
            revision=2,
            cost_revision=0,
        )
        self.assertIs(renewed.cost, KEEP)
        self.assertIs(revised.cost, KEEP)
        self.assertEqual((revised.number, revised.revision, revised.cost_revision), (1, 2, 0))

    def test_coverage_edit_is_a_delta_from_the_displayed_module_baseline(self):
        post = QueryDict("coverage=Engine+service&text_revision=3", mutable=True)
        post.setlist("subjects", ["vehicle-new", "vehicle-kept"])
        change = contract_forms.coverage_values(
            post,
            kind="vehicle",
            baseline_ids=["vehicle-kept", "vehicle-removed"],
            text_revision=3,
        )

        self.assertEqual(change.kind, "vehicle")
        self.assertEqual(change.add, ("vehicle-new",))
        self.assertEqual(change.remove, ("vehicle-removed",))
        self.assertEqual((change.text, change.text_revision), ("Engine service", 3))

    def test_work_form_contract_context_is_module_and_date_scoped(self):
        user = SimpleNamespace(organization=SimpleNamespace(station_zone="UTC"))
        view = SimpleNamespace(
            id="visible-contract",
            name="Visible warranty",
            kind="WARRANTY",
            number="W-1",
        )
        with patch.object(work_pages.contracts, "contracts_in_force", return_value=(view,)) as query:
            context = work_pages._contract_form_context(
                user,
                {"contracts"},
                ASSET_SCOPE,
                SimpleNamespace(pk="asset-1"),
                {"performed_at": "2026-02-03T08:15"},
                {"title": "Record work"},
            )

        query.assert_called_once_with(user, ASSET_SCOPE, "asset-1", date(2026, 2, 3))
        self.assertTrue(context["can_manage_contracts"])
        self.assertEqual(context["contract_rows"][0]["name"], "Visible warranty")

    def test_work_form_hides_contract_names_when_the_date_is_invalid(self):
        user = SimpleNamespace(organization=SimpleNamespace(station_zone="UTC"))
        context = work_pages._contract_form_context(
            user,
            {"contracts"},
            ASSET_SCOPE,
            SimpleNamespace(pk="asset-1"),
            {"performed_at": "not-a-date"},
            {"title": "Record work"},
        )

        self.assertTrue(context["can_manage_contracts"])
        self.assertTrue(context["contract_date_invalid"])
        self.assertEqual(context["contract_rows"], ())

    def test_create_form_binds_cover_to_the_server_permitted_modules(self):
        post = QueryDict("", mutable=True)
        post.update(
            {
                "kind": "WARRANTY",
                "name": "Synthetic warranty",
                "number": "SYN-813",
                "vendor": "vendor-id",
                "start_on": "2026-01-01",
                "end_on": "",
                "asset_coverage": "Annual calibration",
            }
        )
        post.setlist("asset_id", ["asset-id"])
        text, terms, cover = contract_forms.create_values(
            post, cover_kinds={"asset"}, costs_allowed=False
        )

        self.assertEqual(
            (text.kind, text.name, text.number, text.vendor_id),
            ("WARRANTY", "Synthetic warranty", "SYN-813", "vendor-id"),
        )
        self.assertEqual(terms[0].start_on, date(2026, 1, 1))
        self.assertIs(terms[0].cost, KEEP)
        self.assertEqual(
            [(one.kind, one.add, one.remove, one.text) for one in cover],
            [("asset", ("asset-id",), (), "Annual calibration")],
        )

    def test_create_form_rejects_a_module_the_server_did_not_authorize(self):
        post = QueryDict("", mutable=True)
        post.update(
            {
                "kind": "WARRANTY",
                "name": "Synthetic warranty",
                "vendor": "vendor-id",
                "start_on": "2026-01-01",
                "vehicle_coverage": "Ambulance-only coverage",
            }
        )
        post.setlist("asset_id", ["asset-id"])
        with self.assertRaises(ContractRefused) as raised:
            contract_forms.create_values(post, cover_kinds={"asset"}, costs_allowed=False)
        self.assertEqual(raised.exception.reason_code, "INVALID_CONTRACT")

    def test_contract_filters_are_limited_to_projected_fields(self):
        self.assertEqual(
            reports.filter_names(VEHICLE_SCOPE, "contracts"),
            ("search", "state", "vehicle", "vendor", "ended"),
        )
        self.assertEqual(
            reports.filter_names(ASSET_SCOPE, "contracts"),
            ("search", "state", "asset", "vendor", "ended"),
        )
        self.assertEqual(
            reports._filters(
                "contracts",
                {"search": "Synthetic", "state": "active", "ended": "1"},
                ASSET_SCOPE,
            ),
            {"search": "Synthetic", "state": "active", "ended": "1"},
        )
        for invalid in (
            {"vehicle": "123"},
            {"state": "unknown"},
            {"ended": "true"},
            {"search": "x" * 101},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(reports.ReportError):
                reports._filters("contracts", invalid, ASSET_SCOPE)

    def test_report_rows_use_only_the_requested_module_section(self):
        vehicle = SimpleNamespace(name="Visible vehicle")
        asset = SimpleNamespace(name="Visible asset")
        secret = SimpleNamespace(name="Other-module subject must not appear")
        view = SimpleNamespace(
            kind="SERVICE",
            name="Synthetic service agreement",
            vendor_name="Synthetic vendor",
            number="SYN-813",
            state=SimpleNamespace(name="expiring"),
            sections={
                "vehicle": SimpleNamespace(subjects=(secret,)),
                "asset": SimpleNamespace(subjects=(asset,)),
            },
            terms=(
                SimpleNamespace(number=1, start_on=date(2026, 1, 1), end_on=date(2026, 12, 31)),
            ),
            withheld=True,
        )
        contract_module = ModuleType("cya.maintenance.contracts")
        contract_module.contract_list = Mock(return_value=(view,))
        user = SimpleNamespace()
        filters = {
            "search": "Synthetic",
            "state": "expiring",
            "asset": "asset-id",
            "vendor": "vendor-id",
            "ended": "1",
        }
        with patch.dict(sys.modules, {"cya.maintenance.contracts": contract_module}):
            rows = reports._contract_rows(user, ASSET_SCOPE, filters)

        contract_module.contract_list.assert_called_once_with(
            user,
            ASSET_SCOPE,
            search="Synthetic",
            state="expiring",
            subject_id="asset-id",
            vendor_id="vendor-id",
            ended=True,
        )
        self.assertEqual(rows[0]["subjects"], "Visible asset")
        self.assertNotIn("Other-module subject must not appear", str(rows[0]))
        self.assertNotIn("cost", rows[0])
        self.assertEqual(rows[0]["withheld"], "Some details are not shown.")

    def test_contract_report_does_not_render_hidden_or_unprojected_details(self):
        view = SimpleNamespace(
            kind="WARRANTY",
            name="Synthetic warranty",
            vendor_name="Synthetic provider",
            number="",
            state=SimpleNamespace(name="active"),
            sections={"vehicle": SimpleNamespace(subjects=())},
            terms=(
                SimpleNamespace(
                    number=1,
                    start_on=date(2026, 1, 1),
                    end_on=None,
                    cost=Decimal("99999.99"),
                ),
            ),
            costs_shown=False,
            withheld=True,
        )
        contract_module = ModuleType("cya.maintenance.contracts")
        contract_module.contract_list = Mock(return_value=(view,))
        user = SimpleNamespace()
        with patch.dict(sys.modules, {"cya.maintenance.contracts": contract_module}):
            rows = reports._contract_rows(user, VEHICLE_SCOPE, {})
        result = reports.ReportResult(
            VEHICLE_SCOPE,
            "contracts",
            {},
            reports.columns_for(VEHICLE_SCOPE, "contracts"),
            tuple(rows),
            len(rows),
        )

        self.assertNotIn("Term cost", [label for _key, label in result.columns])
        self.assertNotIn("99999.99", reports.render_csv(result).decode("utf-8"))
        self.assertNotIn("99999.99", str(rows))

    def test_contract_file_page_hides_invoice_mark_when_content_is_withheld(self):
        request = SimpleNamespace(method="GET", POST={}, cya_view_as_context=None)
        user = SimpleNamespace()
        view = SimpleNamespace(id="contract-id")
        row = SimpleNamespace(
            id="file-id",
            kind="PDF",
            invoice=True,
            about="vehicle",
            added_at=object(),
            added_by="Synthetic user",
            removed_at=None,
            removed_by="",
            reason="",
            purged_at=None,
            can=frozenset({"remove"}),
        )
        with (
            patch.object(contract_file_pages.commands, "contract_files", return_value=(row,)),
            patch.object(contract_file_pages.commands, "open_contract_file", return_value=None),
            patch.object(contract_file_pages.commands, "may_add_about", return_value=()),
            patch.object(contract_file_pages.navigation, "roles_for", return_value=()),
            patch.object(contract_file_pages, "_url", return_value="/contracts/file/"),
        ):
            context = contract_file_pages.file_context(
                request, user, "vehicle_maintenance", view
            )

        self.assertFalse(context["contract_files"][0]["invoice"])
        self.assertFalse(context["contract_files"][0]["may_open"])

    def test_contract_file_page_shows_invoice_mark_when_content_is_visible(self):
        request = SimpleNamespace(method="GET", POST={}, cya_view_as_context=None)
        user = SimpleNamespace()
        view = SimpleNamespace(id="contract-id")
        row = SimpleNamespace(
            id="file-id",
            kind="PDF",
            invoice=True,
            about="vehicle",
            added_at=object(),
            added_by="Synthetic user",
            removed_at=None,
            removed_by="",
            reason="",
            purged_at=None,
            can=frozenset(),
        )
        with (
            patch.object(contract_file_pages.commands, "contract_files", return_value=(row,)),
            patch.object(
                contract_file_pages.commands,
                "open_contract_file",
                return_value=SimpleNamespace(removed=False),
            ),
            patch.object(contract_file_pages.commands, "may_add_about", return_value=()),
            patch.object(contract_file_pages.navigation, "roles_for", return_value=()),
            patch.object(contract_file_pages, "_url", return_value="/contracts/file/"),
        ):
            context = contract_file_pages.file_context(
                request, user, "vehicle_maintenance", view
            )

        self.assertTrue(context["contract_files"][0]["invoice"])
        self.assertTrue(context["contract_files"][0]["may_open"])
