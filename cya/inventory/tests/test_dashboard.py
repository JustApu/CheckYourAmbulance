from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.test import RequestFactory, SimpleTestCase

from cya.accounts.models import Organization, User
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory.dashboard import (
    WIDGET_BY_KEY,
    InvalidDashboardLayout,
    available_quick_actions,
    available_widget_keys,
    default_layout,
    layout_controls,
    normalized_layout,
    ordered_widgets,
    rendered_layout,
    validate_layout,
    validate_positioned_layout,
)
from cya.inventory.dashboard_data import widget_summaries
from cya.inventory.dashboard_preferences import get_layout, save_layout
from cya.inventory.home_views import home, save_dashboard
from cya.inventory.models import InventoryDashboardPreference
from cya.inventory.registry import READABLE_WHILE_OFFBOARDING, VIEW_AS_READABLE
from cya.inventory.reports import latest_user_activity
from cya.inventory.tests.test_catalog import CatalogCase
from cya.routing.modules import INVENTORY, test_agency_modules


class DashboardLayoutTests(SimpleTestCase):
    def test_receipt_transfer_and_return_actions_require_manage_stock(self):
        permissions = {"can_manage_stock": True}
        self.assertEqual(
            [(row.label, row.permission) for row in available_quick_actions(permissions)],
            [
                ("Receive stock", "can_manage_stock"),
                ("Start a transfer", "can_manage_stock"),
                ("Return stock", "can_manage_stock"),
            ],
        )

    def test_stock_widget_summaries_use_only_permission_filtered_services(self):
        groups = [SimpleNamespace(quantity=3)]
        user = object()
        with (
            patch("cya.inventory.dashboard_data.stock.stock_groups", return_value=(groups, False)),
            patch("cya.inventory.dashboard_data.discrepancies.visible_discrepancies") as visible,
        ):
            visible.return_value.count.return_value = 4
            summaries = widget_summaries(
                user, {"can_view_stock": True, "can_view_discrepancies": True}
            )
        self.assertEqual(
            summaries,
            {
                "stock_levels": "1 visible stock groups; 3 units in the displayed groups.",
                "expiry": "1 expiring or expired stock groups.",
                "discrepancies": "4 active discrepancies.",
            },
        )
        visible.assert_called_once_with(
            user,
            statuses=("OPEN", "INVESTIGATING"),
            show_archived=False,
        )

    def test_discrepancy_summary_uses_its_own_widget_permission(self):
        user = object()
        with patch("cya.inventory.dashboard_data.discrepancies.visible_discrepancies") as visible:
            visible.return_value.count.return_value = 2
            summaries = widget_summaries(
                user,
                {"can_view_discrepancies": True},
                widget_keys=("discrepancies",),
            )
        self.assertEqual(summaries, {"discrepancies": "2 active discrepancies."})
        visible.assert_called_once_with(
            user,
            statuses=("OPEN", "INVESTIGATING"),
            show_archived=False,
        )

    def test_hidden_finance_widget_does_not_load_valuation(self):
        with patch("cya.inventory.dashboard_data.costs.valuation") as valuation:
            summaries = widget_summaries(object(), {"can_view_value": True}, widget_keys=())
        self.assertEqual(summaries, {})
        valuation.assert_not_called()

    def test_activity_preview_requires_the_existing_user_activity_report_permission(self):
        user = object()
        with (
            patch("cya.inventory.reports.available_reports", return_value={}),
            patch("cya.inventory.reports.AuditEvent") as audit_event_model,
        ):
            self.assertEqual(latest_user_activity(user), ())
        audit_event_model.objects.filter.assert_not_called()

    def test_activity_summary_uses_recent_rows_from_the_existing_report_service(self):
        events = ({"action": "INVENTORY_RECEIPT", "actor": "Casey", "outcome": "SUCCEEDED"},)
        with patch(
            "cya.inventory.dashboard_data.reports.latest_user_activity", return_value=events
        ) as activity:
            summaries = widget_summaries(
                object(),
                {"can_manage_destinations": True},
                widget_keys=("recent_activity",),
            )
        self.assertEqual(
            summaries,
            {"recent_activity": "Recent activity: INVENTORY_RECEIPT by Casey (SUCCEEDED)."},
        )
        activity.assert_called_once()

    def test_quick_actions_follow_the_existing_page_permissions(self):
        self.assertEqual(
            [
                (row.label, row.url_name)
                for row in available_quick_actions({"can_count_workflow": True})
            ],
            [("Spot count", "inventory-count-spot")],
        )
        self.assertEqual(available_quick_actions({}), ())

    def test_default_widgets_follow_current_permissions(self):
        self.assertEqual(
            available_widget_keys(
                {"can_view_stock": True, "can_count": True, "can_count_workflow": True}
            ),
            ("quick_actions", "stock_levels", "expiry", "counts"),
        )
        self.assertEqual(
            default_layout({"can_view_value": True}),
            {"order": ["finance"], "hidden": []},
        )
        self.assertEqual(default_layout({}), {"order": [], "hidden": []})

    def test_expiration_widget_links_to_the_filtered_stock_list(self):
        widget = WIDGET_BY_KEY["expiry"]
        self.assertEqual(
            (widget.url_name, widget.url_query), ("inventory-stock", "expiry=attention")
        )

    def test_workflow_widgets_link_to_their_summary_filters(self):
        self.assertEqual(
            (WIDGET_BY_KEY["transfers"].url_name, WIDGET_BY_KEY["transfers"].url_query),
            ("inventory-transfers", "show=in_transit"),
        )
        self.assertEqual(
            (WIDGET_BY_KEY["counts"].url_name, WIDGET_BY_KEY["counts"].url_query),
            ("inventory-counts", "show=open"),
        )
        self.assertEqual(
            (
                WIDGET_BY_KEY["quarantine_holds"].url_name,
                WIDGET_BY_KEY["quarantine_holds"].url_query,
            ),
            ("inventory-stock", "quarantine=only"),
        )

    def test_recent_activity_links_only_for_inventory_settings_users(self):
        widget = WIDGET_BY_KEY["recent_activity"]
        self.assertEqual(
            (widget.url_name, widget.url_query),
            ("inventory-reports", "report=user_activity&run=1"),
        )
        self.assertNotIn("recent_activity", available_widget_keys({"can_view_stock": True}))
        self.assertIn("recent_activity", available_widget_keys({"can_manage_destinations": True}))

    def test_quick_actions_widget_is_available_for_every_action_permission(self):
        for permission in (
            "can_manage_stock",
            "can_count_workflow",
            "can_start_withdrawal",
            "can_adjust",
            "can_use_property_audits",
            "can_scan",
        ):
            with self.subTest(permission=permission):
                granted = {permission: True}
                self.assertIn("quick_actions", available_widget_keys(granted))
                self.assertTrue(available_quick_actions(granted))
                self.assertTrue(
                    all(
                        action.permission == permission
                        for action in available_quick_actions(granted)
                    )
                )

    def test_saved_order_and_hidden_widgets_are_applied(self):
        permissions = {
            "can_view_stock": True,
            "can_transfer": True,
            "can_manage_stock": True,
            "can_manage_destinations": True,
        }
        saved = {
            "order": ["transfers", "expiry", "stock_levels", "quick_actions"],
            "hidden": ["stock_levels"],
        }
        self.assertEqual(
            rendered_layout(permissions, saved),
            ["transfers", "expiry", "quick_actions", "recent_activity"],
        )
        self.assertEqual(
            [widget.key for widget in ordered_widgets(permissions, saved)],
            ["transfers", "expiry", "quick_actions", "recent_activity"],
        )
        self.assertEqual(
            normalized_layout(permissions, saved),
            {
                "order": [
                    "transfers",
                    "expiry",
                    "stock_levels",
                    "quick_actions",
                    "recent_activity",
                ],
                "hidden": ["stock_levels"],
            },
        )

    def test_permission_loss_filters_saved_widgets_without_mutating_preferences(self):
        saved = {
            "order": ["finance", "stock_levels", "quick_actions"],
            "hidden": ["finance"],
        }
        original = {"order": list(saved["order"]), "hidden": list(saved["hidden"])}
        self.assertEqual(
            rendered_layout({"can_view_stock": True}, saved),
            ["stock_levels", "expiry"],
        )
        self.assertEqual(saved, original)
        self.assertEqual(
            rendered_layout(
                {"can_view_stock": True, "can_view_value": True, "can_manage_destinations": True},
                saved,
            ),
            ["stock_levels", "expiry", "recent_activity"],
        )

    def test_stale_or_malformed_saved_layout_fails_closed_to_safe_defaults(self):
        permissions = {"can_view_stock": True}
        for saved in (None, "bad", {"order": "stock_levels", "hidden": []}, {"order": None}):
            with self.subTest(saved=saved):
                self.assertEqual(
                    rendered_layout(permissions, saved),
                    ["stock_levels", "expiry"],
                )

    def test_new_available_widgets_are_appended_to_a_older_saved_order(self):
        saved = {"order": ["stock_levels"], "hidden": ["expiry"]}
        self.assertEqual(
            rendered_layout(
                {"can_view_stock": True, "can_transfer": True, "can_manage_stock": True}, saved
            ),
            ["stock_levels", "quick_actions", "transfers"],
        )

    def test_save_requires_a_complete_permitted_order(self):
        permissions = {"can_view_stock": True, "can_manage_destinations": True}
        layout = {
            "order": ["stock_levels", "expiry", "recent_activity"],
            "hidden": ["expiry"],
        }
        self.assertEqual(validate_layout(permissions, layout["order"], layout["hidden"]), layout)
        invalid = (
            ("not a list", []),
            ([1], []),
            ([], "not a list"),
            (["stock_levels", "expiry", "recent_activity", "stock_levels"], []),
            (["stock_levels", "expiry"], []),
            (["stock_levels", "expiry", "recent_activity", "finance"], []),
            (layout["order"], ["finance"]),
            (layout["order"], ["expiry", "expiry"]),
        )
        for order, hidden in invalid:
            with (
                self.subTest(order=order, hidden=hidden),
                self.assertRaises(InvalidDashboardLayout),
            ):
                validate_layout(permissions, order, hidden)

    def test_accessible_position_fields_produce_a_valid_order(self):
        permissions = {
            "can_view_stock": True,
            "can_transfer": True,
            "can_manage_stock": True,
            "can_manage_destinations": True,
        }
        positions = {
            "quick_actions": "3",
            "stock_levels": "2",
            "expiry": "4",
            "transfers": "1",
            "recent_activity": "5",
        }
        self.assertEqual(
            validate_positioned_layout(permissions, positions, ["expiry"]),
            {
                "order": [
                    "transfers",
                    "stock_levels",
                    "quick_actions",
                    "expiry",
                    "recent_activity",
                ],
                "hidden": ["expiry"],
            },
        )
        for invalid in (
            {**positions, "recent_activity": "4"},
            {key: value for key, value in positions.items() if key != "expiry"},
            {**positions, "expiry": "later"},
            {**positions, "expiry": 4.5},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidDashboardLayout):
                validate_positioned_layout(permissions, invalid, [])

    def test_layout_controls_include_hidden_widgets_in_the_saved_order(self):
        controls = layout_controls(
            {"can_view_stock": True},
            {
                "order": ["expiry", "stock_levels"],
                "hidden": ["stock_levels"],
            },
        )
        self.assertEqual(
            [(row["widget"].key, row["position"], row["hidden"]) for row in controls],
            [
                ("expiry", 1, False),
                ("stock_levels", 2, True),
            ],
        )


class DashboardPreferenceCommandTests(CatalogCase):
    permissions = {"can_view_stock": True, "can_transfer": True}

    def positions(self, keys=None):
        keys = available_widget_keys(self.permissions) if keys is None else keys
        return {key: str(index) for index, key in enumerate(keys, start=1)}

    def save(self, *, actor=None, positions=None, hidden=None, context=None):
        actor = actor or self.crew
        with test_agency_modules({INVENTORY}):
            return save_layout(
                organization_id=str(self.org.pk),
                actor_id=str(actor.pk),
                permissions=self.permissions,
                positions=self.positions() if positions is None else positions,
                hidden=[] if hidden is None else hidden,
                context=self.context(actor) if context is None else context,
            )

    def test_layout_is_saved_per_user_and_audited(self):
        self.save(hidden=["expiry"])
        self.assertEqual(
            get_layout(str(self.org.pk), self.crew.pk),
            {
                "order": list(available_widget_keys(self.permissions)),
                "hidden": ["expiry"],
            },
        )
        self.assertIsNone(get_layout(str(self.org.pk), self.supervisor.pk))
        self.assertEqual(InventoryDashboardPreference.objects.count(), 1)
        audit = AuditEvent.objects.get(action="SAVE_INVENTORY_DASHBOARD")
        self.assertEqual(audit.actor_user_id, self.crew.pk)
        self.assertEqual(audit.target_id, str(self.crew.pk))
        self.assertEqual(audit.new_snapshot["values"]["layout"]["hidden"], ["expiry"])

    def test_reused_operation_id_with_a_different_layout_does_not_apply_the_new_layout(self):
        context = self.context(self.crew)
        original_positions = self.positions()
        self.save(context=context, positions=original_positions, hidden=["expiry"])
        changed_positions = dict(reversed(list(original_positions.items())))

        result = self.save(context=context, positions=changed_positions, hidden=[])

        self.assertTrue(result.operation_reused)
        self.assertEqual(
            get_layout(str(self.org.pk), self.crew.pk),
            {"order": list(original_positions), "hidden": ["expiry"]},
        )

    def test_quarantine_summary_counts_filtered_groups_and_visible_holds(self):
        with patch(
            "cya.inventory.dashboard_data.stock.stock_groups",
            return_value=([object(), object()], False),
        ) as stock_groups:
            summaries = widget_summaries(
                self.crew,
                {"can_hold": True},
                widget_keys=("quarantine_holds",),
            )
        self.assertEqual(
            summaries,
            {
                "quarantine_holds": "2 stock groups in quarantine; 0 active holds in visible history."
            },
        )
        stock_groups.assert_called_once_with(self.crew, limit=200, quarantine_only=True)

    def test_second_save_updates_the_same_row_and_records_the_prior_layout(self):
        self.save(hidden=["expiry"])
        row_id = InventoryDashboardPreference.objects.get().pk
        self.save(positions=dict(reversed(list(self.positions().items()))), hidden=[])
        self.assertEqual(InventoryDashboardPreference.objects.count(), 1)
        self.assertEqual(InventoryDashboardPreference.objects.get().pk, row_id)
        audits = AuditEvent.objects.filter(action="SAVE_INVENTORY_DASHBOARD").order_by(
            "recorded_at"
        )
        self.assertEqual(audits.count(), 2)
        self.assertEqual(audits[1].prior_snapshot["values"]["layout"]["hidden"], ["expiry"])

    def test_concurrent_first_saves_keep_one_row_and_both_audit_changes(self):
        def save(hidden):
            try:
                return self.save(hidden=hidden, context=self.context(self.crew))
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, ([], ["expiry"])))
        self.assertEqual(len(results), 2)
        self.assertEqual(InventoryDashboardPreference.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="SAVE_INVENTORY_DASHBOARD").count(), 2)

    def test_replay_is_idempotent(self):
        context = self.context(self.crew)
        first = self.save(context=context)
        receipt_count = CommandReceipt.objects.count()
        replay = self.save(context=context)
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.body, first.body)
        self.assertEqual(CommandReceipt.objects.count(), receipt_count)

    def test_invalid_or_inaccessible_widgets_are_refused(self):
        with self.assertRaises(InvalidDashboardLayout):
            self.save(positions={"finance": "1"}, hidden=[])
        with self.assertRaises(InvalidDashboardLayout):
            self.save(hidden=["finance"])
        self.assertEqual(InventoryDashboardPreference.objects.count(), 0)

    def test_inactive_user_is_denied(self):
        type(self.crew).objects.filter(pk=self.crew.pk).update(active=False)
        with self.assertRaises(CommandDenied):
            self.save()
        self.assertEqual(InventoryDashboardPreference.objects.count(), 0)

    def test_database_refuses_moving_the_preference_to_another_user(self):
        self.save()
        row = InventoryDashboardPreference.objects.get()
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE inventory_dashboard_preference SET user_id=%s WHERE id=%s",
                [str(self.supervisor.pk), str(row.pk)],
            )

    def test_database_refuses_a_user_from_another_organization(self):
        other = Organization.objects.create(name="Synthetic other agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=other,
            idp_issuer="https://accounts.google.com",
            idp_subject="dashboard-stranger",
            email="dashboard-stranger@example.test",
            display_name="Dashboard stranger",
        )
        with self.assertRaises(DatabaseError), transaction.atomic():
            InventoryDashboardPreference.objects.create(
                organization=self.org,
                user=stranger,
                layout={"order": [], "hidden": []},
                updated_at=self.now,
            )

    def test_home_page_saves_a_layout_and_redirects(self):
        keys = ("quick_actions", "stock_levels")
        request = RequestFactory().post(
            "/inventory/",
            {
                "operation_id": str(uuid4()),
                **{f"position-{key}": str(index) for index, key in enumerate(keys, 1)},
                "hidden": ["stock_levels"],
            },
        )
        request.cya_user = self.crew
        with (
            test_agency_modules({INVENTORY}),
            patch("cya.inventory.dashboard.available_widget_keys", return_value=keys),
            patch("cya.inventory.dashboard_preferences.save_layout") as save,
        ):
            save.return_value.operation_reused = False
            response = save_dashboard(request)
        self.assertEqual(response.status_code, 302)
        self.assertIn("saved=1", response.headers["Location"])
        save.assert_called_once()
        self.assertEqual(save.call_args.kwargs["hidden"], ["stock_levels"])

    def test_reused_operation_id_shows_conflict_and_preserves_submitted_controls(self):
        keys = ("quick_actions", "stock_levels")
        request = RequestFactory().post(
            "/inventory/",
            {
                "operation_id": str(uuid4()),
                "position-quick_actions": "2",
                "position-stock_levels": "1",
                "hidden": ["quick_actions"],
            },
        )
        request.cya_user = self.crew
        with (
            test_agency_modules({INVENTORY}),
            patch("cya.inventory.dashboard.available_widget_keys", return_value=keys),
            patch("cya.inventory.dashboard_preferences.save_layout") as save,
        ):
            save.return_value.operation_reused = True
            response = save_dashboard(request)

        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Your new layout was not saved", status_code=409)
        self.assertContains(
            response,
            'name="position-quick_actions" type="number" min="1" max="2" step="1" value="2"',
            status_code=409,
        )
        self.assertContains(response, 'value="quick_actions" checked', status_code=409)
        self.assertNotContains(response, request.POST["operation_id"], status_code=409)

    def test_one_summary_failure_does_not_hide_other_widget_summaries(self):
        request = RequestFactory().get("/inventory/")
        request.cya_user = self.admin

        def summary(_user, _permissions, widget_keys):
            key = tuple(widget_keys)[0]
            if key == "finance":
                raise DatabaseError("synthetic valuation outage")
            return {key: f"{key} is available"}

        with (
            test_agency_modules({INVENTORY}),
            patch(
                "cya.inventory.dashboard.ordered_widgets",
                return_value=(WIDGET_BY_KEY["stock_levels"], WIDGET_BY_KEY["finance"]),
            ),
            patch("cya.inventory.dashboard_data.widget_summaries", side_effect=summary),
        ):
            response = home(request)

        self.assertContains(response, "stock_levels is available")
        self.assertContains(response, "Some dashboard summaries are temporarily unavailable.")
        self.assertNotContains(response, "finance is available")

    def test_due_audit_count_is_visible_above_the_collapsed_page_directory(self):
        request = RequestFactory().get("/inventory/")
        request.cya_user = self.admin
        schedules = (SimpleNamespace(state="due"), SimpleNamespace(state="overdue"))
        with (
            test_agency_modules({INVENTORY}),
            patch("cya.inventory.property_audits.visible_schedules", return_value=schedules),
        ):
            response = home(request)

        self.assertContains(response, "2 property audits due.")
        html = response.content.decode()
        self.assertLess(
            html.index("2 property audits due."), html.index("Browse all Inventory pages")
        )

    def test_read_route_does_not_accept_dashboard_changes(self):
        request = RequestFactory().post("/inventory/", {"operation_id": str(uuid4())})
        request.cya_user = self.crew
        with test_agency_modules({INVENTORY}):
            response = home(request)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(InventoryDashboardPreference.objects.count(), 0)

    def test_dashboard_save_is_not_a_view_as_or_offboarding_read_route(self):
        self.assertNotIn("inventory-dashboard-save", VIEW_AS_READABLE)
        self.assertNotIn("inventory-dashboard-save", READABLE_WHILE_OFFBOARDING)

    def test_home_page_shows_default_widgets_and_keeps_all_page_links(self):
        request = RequestFactory().get("/inventory/")
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            response = home(request)
        self.assertContains(response, "Arrange or hide dashboard widgets")
        self.assertContains(response, "Browse all Inventory pages")
        self.assertContains(response, "Stock levels")
        self.assertContains(response, "Recent activity")
