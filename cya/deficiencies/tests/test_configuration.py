"""Administrator category and severity configuration is audited and append-only (issue #526)."""

import importlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps
from django.db import close_old_connections, connection
from django.test import RequestFactory
from django.utils import timezone

from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies import commands as deficiency_commands
from cya.deficiencies import configuration, configuration_api, configuration_views
from cya.deficiencies.commands import assign_deficiency
from cya.deficiencies.models import (
    Deficiency,
    DeficiencyCategory,
    DeficiencyEvent,
    DeficiencySeverity,
)
from cya.deficiencies.service import DeficiencyError
from cya.deficiencies.tests.support import DeficiencyCase
from cya.inspections.workflows import report_options
from cya.shell import views as shell_views


class DeficiencyConfigurationTests(DeficiencyCase):
    def category_change(self, *, category_id=None, actor=None, **values):
        return configuration.configure_category(
            category_id=category_id,
            label=values.get("label", "New category"),
            supply_related=values.get("supply_related", False),
            vehicle_related=values.get("vehicle_related", False),
            active=values.get("active", True),
            **self.context(actor or self.admin),
        )

    def test_marking_a_category_vehicle_related_is_an_audited_revision(self):
        """SPEC 15.6.0 DEF-9: the flag changes only by an Administrator's audited revision."""
        result = self.category_change(
            category_id=self.plain.stable_category_id,
            label=self.plain.label,
            vehicle_related=True,
        )
        revised = DeficiencyCategory.objects.get(
            stable_category_id=self.plain.stable_category_id, revision=2
        )
        self.assertTrue(revised.vehicle_related)
        self.assertFalse(DeficiencyCategory.objects.get(pk=self.plain.pk).vehicle_related)
        audit = next(
            event
            for event in AuditEvent.objects.filter(action=configuration.CATEGORY_COMMAND)
            if event.new_snapshot["values"]["revision_id"] == str(revised.pk)
        )
        self.assertFalse(audit.prior_snapshot["values"]["vehicle_related"])
        self.assertTrue(audit.new_snapshot["values"]["vehicle_related"])
        self.assertEqual(result.body["revision"], 2)
        with self.assertRaises(CommandDenied):
            self.category_change(
                category_id=self.plain.stable_category_id,
                label=self.plain.label,
                vehicle_related=False,
                actor=self.supervisor,
            )

    def severity_change(self, *, actor=None, **values):
        return configuration.configure_severity(
            code=values.get("code", "CUSTOM"),
            label=values.get("label", "Custom"),
            description=values.get("description", "Synthetic criteria."),
            rank=values.get("rank", 5),
            active=values.get("active", True),
            **self.context(actor or self.admin),
        )

    def assign_to_supply(self, deficiency_id):
        latest = DeficiencyEvent.objects.filter(deficiency_id=deficiency_id).latest("sequence")
        return assign_deficiency(
            deficiency_id=deficiency_id,
            assignee_id=str(self.supply.pk),
            expected_event_id=str(latest.pk),
            **self.context(self.supply),
        )

    def test_category_revision_is_immediate_audited_and_keeps_reported_meaning(self):
        earlier = self.failed(create=self.new_fields(self.stock))
        before = earlier.body["deficiency_ids"][0]
        result = self.category_change(
            category_id=self.stock.stable_category_id,
            label="Other supplies",
            supply_related=False,
            vehicle_related=False,
        )
        revised = DeficiencyCategory.objects.get(
            stable_category_id=self.stock.stable_category_id, revision=2
        )
        later = self.failed(
            create=self.new_fields(self.stock), acknowledges_check_id=earlier.body["check_id"]
        )
        after = later.body["deficiency_ids"][0]
        self.assertEqual(Deficiency.objects.get(pk=before).category_version_id, self.stock.pk)
        self.assertEqual(Deficiency.objects.get(pk=after).category_version_id, revised.pk)
        self.assign_to_supply(before)
        with self.assertRaises(CommandDenied):
            self.assign_to_supply(after)
        self.assertGreaterEqual(revised.effective_at, self.now)
        audit = next(
            event
            for event in AuditEvent.objects.filter(action=configuration.CATEGORY_COMMAND)
            if event.new_snapshot["values"]["revision_id"] == str(revised.pk)
        )
        receipt = CommandReceipt.objects.get(pk=audit.command_id)
        self.assertEqual(revised.effective_at, receipt.recorded_at)
        self.assertEqual(audit.actor_user_id, str(self.admin.pk))
        self.assertIn("ADMINISTRATOR", audit.roles_at_time)
        self.assertTrue(audit.prior_snapshot["values"]["supply_related"])
        self.assertFalse(audit.new_snapshot["values"]["supply_related"])
        self.assertEqual(result.body["revision"], 2)
        as_of = configuration.configuration_history(str(self.org.pk), as_of=self.now)
        pinned_history = [
            row
            for row in as_of["category_history"]
            if row["category_id"] == self.stock.stable_category_id
        ]
        self.assertEqual([row["revision"] for row in pinned_history], [1])

    def test_retiring_last_category_is_refused_and_reactivating_appends(self):
        # Retire every other current category first, leaving the stock category active.
        for row in DeficiencyCategory.objects.filter(organization=self.org):
            if row.stable_category_id != self.stock.stable_category_id:
                self.category_change(
                    category_id=row.stable_category_id,
                    label=row.label,
                    supply_related=row.supply_related,
                    vehicle_related=row.vehicle_related,
                    active=False,
                )
        with self.assertRaises(DeficiencyError) as caught:
            self.category_change(
                category_id=self.stock.stable_category_id,
                label=self.stock.label,
                supply_related=self.stock.supply_related,
                vehicle_related=self.stock.vehicle_related,
                active=False,
            )
        self.assertEqual(caught.exception.code, "LAST_ACTIVE_CATEGORY")
        self.category_change(label="Temporary category")
        self.category_change(
            category_id=self.stock.stable_category_id,
            label=self.stock.label,
            supply_related=self.stock.supply_related,
            vehicle_related=self.stock.vehicle_related,
            active=False,
        )
        self.category_change(
            category_id=self.stock.stable_category_id,
            label=self.stock.label,
            supply_related=self.stock.supply_related,
            vehicle_related=self.stock.vehicle_related,
            active=True,
        )
        revisions = list(
            DeficiencyCategory.objects.filter(
                organization=self.org, stable_category_id=self.stock.stable_category_id
            )
            .order_by("revision")
            .values_list("active", flat=True)
        )
        self.assertEqual(revisions, [True, False, True])

    def test_category_migration_refuses_reverse_after_retirement(self):
        migration = importlib.import_module("cya.deficiencies.migrations.0004_category_active")
        self.category_change(
            category_id=self.plain.stable_category_id,
            label=self.plain.label,
            supply_related=self.plain.supply_related,
            vehicle_related=self.plain.vehicle_related,
            active=False,
        )
        editor = SimpleNamespace(connection=connection)
        with self.assertRaisesRegex(RuntimeError, "cannot reverse cya_deficiencies 0004"):
            migration.refuse_reverse_after_retirement(apps, editor)

    def test_configuration_writes_are_administrator_only(self):
        with self.assertRaises(CommandDenied):
            self.category_change(actor=self.crew)
        with self.assertRaises(CommandDenied):
            self.severity_change(actor=self.crew)

    def test_severity_revisions_require_unique_active_ranks_and_keep_one_active(self):
        with self.assertRaises(DeficiencyError) as duplicate:
            self.severity_change(code="CUSTOM", rank=1)
        self.assertEqual(duplicate.exception.code, "DUPLICATE_ACTIVE_RANK")
        for row in DeficiencySeverity.objects.filter(organization=self.org):
            if row.code != "LOW":
                configuration.configure_severity(
                    code=row.code,
                    label=row.label,
                    description=row.description,
                    rank=row.rank,
                    active=False,
                    **self.context(self.admin),
                )
        with self.assertRaises(DeficiencyError) as last:
            configuration.configure_severity(
                code="LOW",
                label="Low",
                description="Low criteria.",
                rank=1,
                active=False,
                **self.context(self.admin),
            )
        self.assertEqual(last.exception.code, "LAST_ACTIVE_SEVERITY")

    def test_a_retired_severity_whose_rank_was_reused_is_restored_at_a_free_rank(self):
        # Issue #553: retire MEDIUM (rank 2), give rank 2 to a new level, then restore MEDIUM. Its
        # old rank is refused; the free rank the configuration screen offers is accepted.
        medium = dict(code="MEDIUM", label="Medium", description="Synthetic medium criteria.")
        self.severity_change(**medium, rank=2, active=False)
        self.severity_change(code="CUSTOM", rank=2)
        with self.assertRaises(DeficiencyError) as reused:
            self.severity_change(**medium, rank=2, active=True)
        self.assertEqual(reused.exception.code, "DUPLICATE_ACTIVE_RANK")
        self.severity_change(**medium, rank=5, active=True)
        active = {
            code: rank
            for code, rank, is_active in (
                (row.code, row.rank, row.active)
                for row in configuration._current_severities(self.org.pk).values()
            )
            if is_active
        }
        self.assertEqual(active, {"LOW": 1, "CUSTOM": 2, "HIGH": 3, "CRITICAL": 4, "MEDIUM": 5})

    def test_reordering_appends_all_changed_revisions_in_one_receipt(self):
        result = configuration.reorder_severities(
            ranks={"LOW": 2, "MEDIUM": 1, "HIGH": 3, "CRITICAL": 4},
            **self.context(self.admin),
        )
        self.assertEqual(
            {(row["code"], row["revision"], row["rank"]) for row in result.body["severities"]},
            {("LOW", 2, 2), ("MEDIUM", 2, 1)},
        )
        rows = list(DeficiencySeverity.objects.filter(organization=self.org, revision=2))
        self.assertEqual({row.code for row in rows}, {"LOW", "MEDIUM"})
        self.assertEqual(len({row.effective_at for row in rows}), 1)
        events = AuditEvent.objects.filter(action=configuration.SEVERITY_REORDER_COMMAND)
        self.assertEqual(events.count(), 1)
        self.assertEqual(events.values_list("command_id", flat=True).distinct().count(), 1)
        event = events.get()
        self.assertEqual(
            {row["code"]: row["rank"] for row in event.prior_snapshot["values"]["severities"]},
            {"LOW": 1, "MEDIUM": 2},
        )
        self.assertEqual(
            {row["code"]: row["rank"] for row in event.new_snapshot["values"]["severities"]},
            {"LOW": 2, "MEDIUM": 1},
        )

    def test_configuration_history_returns_active_retired_and_audit_attribution(self):
        created = self.category_change()
        self.category_change(
            category_id=created.body["stable_category_id"],
            label="New category",
            supply_related=False,
            vehicle_related=False,
            active=False,
        )
        view = configuration.configuration_history(str(self.org.pk))
        history = [
            row
            for row in view["category_history"]
            if row["category_id"] == created.body["stable_category_id"]
        ]
        self.assertEqual([row["revision"] for row in history], [1, 2])
        self.assertEqual(history[1]["actor_user_id"], str(self.admin.pk))
        self.assertEqual(history[1]["actor_display_name"], self.admin.display_name)
        current = next(
            row
            for row in view["categories"]
            if row["category_id"] == created.body["stable_category_id"]
        )
        self.assertFalse(current["active"])

    def test_reporter_choices_exclude_retired_categories(self):
        self.category_change(
            category_id=self.plain.stable_category_id,
            label=self.plain.label,
            supply_related=False,
            vehicle_related=False,
            active=False,
        )
        options = report_options(str(self.org.pk), timezone.now())
        category_ids = {row["id"] for row in options["categories"]}
        self.assertNotIn(self.plain.stable_category_id, category_ids)
        self.assertIn(self.stock.stable_category_id, category_ids)

    def test_report_racing_category_retirement_is_ordered_by_the_configuration_lock(self):
        barrier = Barrier(2)

        def run(operation):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return operation()
            except Exception as error:  # report each thread outcome in the main assertion
                return error
            finally:
                close_old_connections()

        jobs = [
            lambda: self.failed(create=self.new_fields(self.plain)),
            lambda: self.category_change(
                category_id=self.plain.stable_category_id,
                label=self.plain.label,
                supply_related=self.plain.supply_related,
                vehicle_related=self.plain.vehicle_related,
                active=False,
            ),
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run, job) for job in jobs]
            report, retirement = [future.result(timeout=120) for future in futures]
        self.assertFalse(isinstance(retirement, Exception), retirement)
        if isinstance(report, Exception):
            self.assertEqual(report.code, "UNKNOWN_CATEGORY")
            self.assertEqual(Deficiency.objects.count(), 0)
            return
        self.assertTrue(hasattr(report, "body"), report)
        row = Deficiency.objects.get(pk=report.body["deficiency_ids"][0])
        retired = DeficiencyCategory.objects.get(
            stable_category_id=self.plain.stable_category_id, revision=2
        )
        self.assertEqual(row.category_version_id, self.plain.pk)
        self.assertLessEqual(row.recorded_at, retired.effective_at)

    def test_two_independent_reports_can_hold_shared_organization_locks(self):
        second_crew = self.make_user("crew-two")
        self.grant(second_crew, "CREW")
        barrier = Barrier(2)
        original = deficiency_commands.locked_identities

        @contextmanager
        def synchronized_locks(*args, **kwargs):
            self.assertTrue(kwargs.get("share_organization"))
            with original(*args, **kwargs) as identities:
                barrier.wait(timeout=10)
                yield identities

        def report(vehicle, actor):
            close_old_connections()
            try:
                return deficiency_commands.report_deficiency(
                    vehicle_id=str(vehicle.pk),
                    target={"item_id": str(self.suction.pk)},
                    **self.new_fields(self.plain),
                    **self.context(actor),
                )
            except Exception as error:
                return error
            finally:
                close_old_connections()

        with patch.object(deficiency_commands, "locked_identities", synchronized_locks):
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(
                    pool.map(
                        lambda args: report(*args),
                        zip(self.vehicles, (self.crew, second_crew), strict=True),
                    )
                )
        self.assertTrue(all(hasattr(outcome, "body") for outcome in outcomes), outcomes)
        self.assertEqual(Deficiency.objects.count(), 2)

    def test_concurrent_severity_creations_cannot_share_an_active_rank(self):
        barrier = Barrier(2)

        def create(code):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return configuration.configure_severity(
                    code=code,
                    label=code,
                    description="A concurrent test level.",
                    rank=5,
                    active=True,
                    **self.context(self.admin),
                )
            except Exception as error:
                return error
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(create, ("CUSTOM_A", "CUSTOM_B")))
        committed = [outcome for outcome in outcomes if hasattr(outcome, "body")]
        refused = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
        self.assertEqual(len(committed), 1, outcomes)
        self.assertEqual(len(refused), 1, outcomes)
        self.assertIsInstance(refused[0], DeficiencyError)
        self.assertEqual(refused[0].code, "DUPLICATE_ACTIVE_RANK")

    def test_concurrent_category_retirements_keep_one_category_active(self):
        barrier = Barrier(2)

        def retire(category):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return self.category_change(
                    category_id=category.stable_category_id,
                    label=category.label,
                    supply_related=category.supply_related,
                    vehicle_related=category.vehicle_related,
                    active=False,
                )
            except Exception as error:
                return error
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(retire, (self.plain, self.stock)))
        committed = [outcome for outcome in outcomes if hasattr(outcome, "body")]
        refused = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
        self.assertEqual(len(committed), 1, outcomes)
        self.assertEqual(len(refused), 1, outcomes)
        self.assertIsInstance(refused[0], DeficiencyError)
        self.assertEqual(refused[0].code, "LAST_ACTIVE_CATEGORY")
        current = configuration.configuration_history(str(self.org.pk))["categories"]
        self.assertEqual(sum(row["active"] for row in current), 1)

    def test_operation_replay_returns_the_original_revision_without_another_write(self):
        context = self.context(self.admin)
        arguments = {
            "category_id": None,
            "label": "Replay category",
            "supply_related": False,
            "vehicle_related": False,
            "active": True,
            **context,
        }
        first = configuration.configure_category(**arguments)
        count = DeficiencyCategory.objects.count()
        replay = configuration.configure_category(**arguments)
        self.assertFalse(first.replayed)
        self.assertTrue(replay.replayed)
        self.assertEqual(first.body, replay.body)
        self.assertEqual(DeficiencyCategory.objects.count(), count)

    def test_malformed_configuration_is_rejected_before_a_revision_is_written(self):
        before_categories = DeficiencyCategory.objects.count()
        before_severities = DeficiencySeverity.objects.count()
        with self.assertRaises(DeficiencyError) as category_error:
            self.category_change(label=" " * 201)
        self.assertEqual(category_error.exception.code, "INVALID_CONFIGURATION")
        with self.assertRaises(DeficiencyError) as severity_error:
            self.severity_change(code="lowercase")
        self.assertEqual(severity_error.exception.code, "INVALID_CONFIGURATION")
        self.assertEqual(DeficiencyCategory.objects.count(), before_categories)
        self.assertEqual(DeficiencySeverity.objects.count(), before_severities)


class DeficiencyConfigurationApiTests(DeficiencyCase):
    def request(self, method, view, *, actor, payload=None):
        factory = RequestFactory()
        if method == "GET":
            request = factory.get("/api/v1/deficiency-configuration")
        else:
            request = factory.post(
                "/api/v1/deficiency-configuration/categories",
                data=json.dumps(payload),
                content_type="application/json",
            )
        request.cya_user = actor
        return view(request)

    def test_history_api_lists_current_retired_and_full_history_for_an_administrator(self):
        created = configuration.configure_category(
            category_id=None,
            label="API category",
            supply_related=False,
            vehicle_related=False,
            active=True,
            **self.context(self.admin),
        )
        configuration.configure_category(
            category_id=created.body["stable_category_id"],
            label="API category",
            supply_related=False,
            vehicle_related=False,
            active=False,
            **self.context(self.admin),
        )
        configuration.configure_severity(
            code="API_LEVEL",
            label="API level",
            description="A test level for API history.",
            rank=5,
            active=True,
            **self.context(self.admin),
        )
        configuration.configure_severity(
            code="API_LEVEL",
            label="API level",
            description="A test level for API history.",
            rank=5,
            active=False,
            **self.context(self.admin),
        )
        response = self.request("GET", configuration_api.configuration_history, actor=self.admin)
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.content)
        entry = next(
            row
            for row in body["category_history"]
            if row["category_id"] == created.body["stable_category_id"]
        )
        self.assertTrue(entry["active"])
        current = next(
            row
            for row in body["categories"]
            if row["category_id"] == created.body["stable_category_id"]
        )
        self.assertFalse(current["active"])
        self.assertEqual(current["actor_user_id"], str(self.admin.pk))
        self.assertEqual(current["actor_display_name"], self.admin.display_name)
        self.assertTrue(current["effective_at_display"])
        level_history = [row for row in body["severity_history"] if row["code"] == "API_LEVEL"]
        self.assertEqual([row["revision"] for row in level_history], [1, 2])
        current_level = next(row for row in body["severities"] if row["code"] == "API_LEVEL")
        self.assertFalse(current_level["active"])
        refused = self.request("GET", configuration_api.configuration_history, actor=self.crew)
        self.assertEqual(refused.status_code, 403)

    def test_category_api_replays_safely_and_denies_non_administrators(self):
        payload = {
            "operation_id": str(uuid4()),
            "label": "API category",
            "supply_related": False,
            "vehicle_related": False,
            "active": True,
        }
        first = self.request(
            "POST", configuration_api.categories, actor=self.admin, payload=payload
        )
        count = DeficiencyCategory.objects.count()
        replay = self.request(
            "POST", configuration_api.categories, actor=self.admin, payload=payload
        )
        self.assertEqual((first.status_code, replay.status_code), (201, 201))
        self.assertEqual(DeficiencyCategory.objects.count(), count)
        refused = self.request(
            "POST", configuration_api.categories, actor=self.crew, payload=payload
        )
        self.assertEqual(
            (refused.status_code, json.loads(refused.content)["code"]), (403, "FORBIDDEN")
        )

    def test_severity_and_atomic_reorder_apis_commit_configuration(self):
        created = self.request(
            "POST",
            configuration_api.severities,
            actor=self.admin,
            payload={
                "operation_id": str(uuid4()),
                "code": "API_LEVEL",
                "label": "API level",
                "description": "A level configured through the API.",
                "rank": 5,
                "active": True,
            },
        )
        self.assertEqual(created.status_code, 201)
        reordered = self.request(
            "POST",
            configuration_api.reorder_severities,
            actor=self.admin,
            payload={
                "operation_id": str(uuid4()),
                "ranks": {
                    "LOW": 2,
                    "MEDIUM": 1,
                    "HIGH": 3,
                    "CRITICAL": 4,
                    "API_LEVEL": 5,
                },
            },
        )
        self.assertEqual(reordered.status_code, 200)
        level = DeficiencySeverity.objects.get(organization=self.org, code="LOW", revision=2)
        self.assertEqual(level.rank, 2)

    def test_configuration_api_rejects_malformed_and_unknown_fields(self):
        factory = RequestFactory()
        malformed = factory.post(
            "/api/v1/deficiency-configuration/categories",
            data="{",
            content_type="application/json",
        )
        malformed.cya_user = self.admin
        response = configuration_api.categories(malformed)
        self.assertEqual(
            (response.status_code, json.loads(response.content)["code"]),
            (400, "MALFORMED_REQUEST"),
        )
        response = self.request(
            "POST",
            configuration_api.categories,
            actor=self.admin,
            payload={
                "operation_id": str(uuid4()),
                "label": "API category",
                "supply_related": False,
                "vehicle_related": False,
                "active": True,
                "unexpected": True,
            },
        )
        self.assertEqual(
            (response.status_code, json.loads(response.content)["code"]),
            (400, "MALFORMED_REQUEST"),
        )


class DeficiencyConfigurationPageTests(DeficiencyCase):
    def test_configuration_page_is_admin_only_and_points_at_its_apis(self):
        factory = RequestFactory()
        admin_request = factory.get("/administration/deficiency-configuration/")
        admin_request.cya_user = self.admin
        response = configuration_views.configuration_page(admin_request)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("api/v1/deficiency-configuration", html)
        self.assertIn("api/v1/deficiency-configuration/categories", html)
        self.assertIn("api/v1/deficiency-configuration/severities", html)
        # Issue #538: one row per entry, active levels ordered with a single Save order (Move up and
        # Move down are built per row by the script), retired levels listed apart, pills for flags.
        self.assertIn('<ul id="configuration-categories" class="config-list"', html)
        self.assertIn('<ol id="configuration-severities" class="config-list config-order"', html)
        self.assertIn(
            '<button id="configuration-save-order" class="button primary" type="button">', html
        )
        self.assertIn('id="configuration-retired-severities"', html)
        self.assertIn(
            '<label class="role-option"><input type="checkbox" name="vehicle_related">', html
        )
        self.assertNotIn("Reorder active severity levels", html)
        self.assertNotIn("(revision", html)
        # Issue #532: the status region can take focus, so a save's result is where focus lands
        # once the tables are rebuilt; the add forms rely on required fields after they are cleared.
        self.assertIn(
            '<p id="configuration-status" role="status" aria-live="polite" tabindex="-1">', html
        )
        self.assertIn('<input id="new-category-label" name="label" maxlength="200" required>', html)
        self.assertNotIn("novalidate", html)

        landing_request = factory.get("/administration/")
        landing_request.cya_user = self.admin
        landing = shell_views.administration(landing_request)
        self.assertEqual(landing.status_code, 200)
        self.assertIn("Deficiency categories and severity", landing.content.decode())

        supervisor_request = factory.get("/administration/")
        supervisor_request.cya_user = self.supervisor
        supervisor_landing = shell_views.administration(supervisor_request)
        self.assertEqual(supervisor_landing.status_code, 200)
        self.assertNotIn("Deficiency categories and severity", supervisor_landing.content.decode())

        crew_request = factory.get("/administration/deficiency-configuration/")
        crew_request.cya_user = self.crew
        refused = configuration_views.configuration_page(crew_request)
        self.assertEqual(refused.status_code, 403)
