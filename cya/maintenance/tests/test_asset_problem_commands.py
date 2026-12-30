"""The commands of a problem about an asset (SPEC EQC-11, MAZ-6, NOT-9, issue #836)."""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import timedelta
from io import StringIO
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from cya.authorization.commands import change_role
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.deficiencies import (
    acknowledgement,
    closure,
    commands,
    dependency,
    expansion,
    extensions,
    overdue,
    service,
    suspension,
)
from cya.deficiencies.asset_report import report_asset_problem
from cya.deficiencies.categories import ensure_default_categories
from cya.deficiencies.models import (
    CheckSuspension,
    Deficiency,
    DeficiencyAffectedItem,
    DeficiencyCategory,
    DeficiencyEvent,
    DeficiencyLock,
    DeficiencyProjection,
    DeficiencySeverity,
    VerificationScopeRow,
)
from cya.deficiencies.service import DeficiencyError
from cya.deficiencies.severity import ensure_default_severities
from cya.equipment_maintenance import checklist_commands
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.maintenance import assets
from cya.maintenance.access import current_grants
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.grants import set_role_groups
from cya.maintenance.tests.test_asset_problem_database import MODULES, AssetProblemDatabaseCase
from cya.notifications.models import NotificationOutbox
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    notification_events,
    test_agency_modules,
)
from cya.testing.agency_case import other_agency
from cya.testing.equipment_checks import open_equipment_checks

COMMAND = "cya.deficiencies.management.commands.notify_overdue"
CHECK, MANAGE, ADMINISTRATOR = "check_equipment", "manage_checks", "administrator"


class AssetProblemCommandCase(AssetProblemDatabaseCase):
    """`officer` has no built-in say over an asset; the crew checks and a supervisor manages."""

    def setUp(self):
        super().setUp()
        self.set_acknowledgement_limit()
        self.officer = self.make_user("officer")
        self.grant(self.officer, "SUPPLY_OFFICER")
        change_role(
            target_id=str(self.officer.pk),
            role="CREW",
            action="REVOKE",
            **self.context(self.admin),
        )
        self.power, self.leads = (row["asset_item_id"] for row in self.monitor[1])

    def set_acknowledgement_limit(self):
        acknowledgement.set_acknowledgement_maximum(maximum_days=5, **self.context(self.admin))

    def category(self, **marks):
        found = DeficiencyCategory.objects.filter(
            organization=self.org, **{"vehicle_related": False, "supply_related": False, **marks}
        ).first()
        return str(found.stable_category_id)

    def values(self, **changes):
        return {
            "asset_id": self.monitor[0],
            "category_id": self.category(),
            "severity": DeficiencySeverity.objects.filter(organization=self.org).first().code,
            "summary": "Synthetic problem",
            "description": "Synthetic description.",
            **changes,
        }

    def report(self, actor=None, **changes):
        result = report_asset_problem(**self.values(**changes), **self.context(actor or self.crew))
        return result.body["deficiency_id"]

    def on_a_vehicle(self):
        """An open problem on a vehicle, with the rows its commands lock and read."""
        header = self.problem(vehicle=self.vehicles[0])
        DeficiencyLock.objects.create(organization=self.org, deficiency=header)
        DeficiencyProjection.objects.create(
            organization=self.org,
            deficiency=header,
            status="OPEN",
            severity_version=header.severity_version,
            last_applied_event=service.last_event(str(header.pk)),
        )
        return str(header.pk)

    def last(self, problem_id):
        return str(service.last_event(problem_id).pk)

    def do(self, command, problem_id, actor=None, **values):
        return command(
            deficiency_id=problem_id,
            expected_event_id=self.last(problem_id),
            about_asset=True,
            **values,
            **self.context(actor or self.supervisor),
        )

    def in_progress(self, **changes):
        problem_id = self.report(**changes)
        self.do(commands.assign_deficiency, problem_id, assignee_id=str(self.crew.pk))
        self.do(commands.start_work, problem_id)
        return problem_id

    def status(self, problem_id):
        return DeficiencyProjection.all_subjects.get(deficiency_id=problem_id).status

    def groups(self, role, *groups):
        held = current_grants(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        set_role_groups(
            module=EQUIPMENT_MAINTENANCE,
            role_id=role,
            expected_groups={group for group, roles in held.items() if role in roles},
            groups=groups,
            **self.context(self.admin),
        )

    def refused(self, code, call):
        with self.assertRaises(DeficiencyError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)

    def new_version(self, *keep):
        """A checklist version with only these items of the monitor."""
        old = EquipmentChecklistVersionItem.objects.filter(
            version_id=self.monitor[1][0]["asset_item_version_id"]
        ).order_by("position")
        checklist_commands.save_checklist_draft(
            user=self.admin,
            asset_id=self.monitor[0],
            checklist_id=str(old[0].checklist_id),
            source_version_id=str(old[0].version_id),
            expected_draft_id=None,
            expected_revision=0,
            items=[
                {
                    "name": row.name,
                    "instructions": "",
                    "kind": "condition",
                    "item_id": str(row.item_id),
                }
                for row in old
                if str(row.item_id) in keep
            ],
            **self.context(self.admin),
        )
        return self.publish_asset(self.monitor[0])


class AssetProblemReportTests(AssetProblemCommandCase):
    def test_a_report_names_the_item_and_its_version(self):
        problem_id = self.report(item_id=self.power)
        header = Deficiency.all_subjects.get(pk=problem_id)
        self.assertEqual(
            (str(header.asset_id), str(header.asset_item_id), header.vehicle_id, header.item_id),
            (self.monitor[0], self.power, None, None),
        )
        affected = DeficiencyAffectedItem.objects.get(deficiency_id=problem_id)
        self.assertEqual(
            str(affected.asset_item_version_id), self.monitor[1][0]["asset_item_version_id"]
        )
        self.assertFalse(Deficiency.objects.filter(pk=problem_id).exists())

    def test_a_report_about_the_whole_asset_names_any_number_of_items(self):
        for items in (None, [], [self.leads], [self.power, self.leads]):
            problem_id = self.report(item_ids=items)
            rows = DeficiencyAffectedItem.objects.filter(deficiency_id=problem_id)
            self.assertEqual({str(row.asset_item_id) for row in rows}, set(items or []))

    def test_an_asset_needs_no_checklist(self):
        bare = assets.create_equipment_asset(
            values={"asset_tag": "BARE-1", "name": "Synthetic bare"}, **self.context(self.admin)
        ).body["asset_id"]
        self.report(asset_id=bare)
        self.refused(
            "ITEM_NOT_IN_CHECKLIST", lambda: self.report(asset_id=bare, item_id=self.power)
        )

    def test_what_a_report_may_not_name(self):
        other = self.pump[1][0]["asset_item_id"]
        for code, changes in (
            ("ITEM_NOT_IN_CHECKLIST", {"item_id": other}),
            ("ITEM_NOT_IN_CHECKLIST", {"item_ids": [self.power, other]}),
            ("MALFORMED_REQUEST", {"item_ids": [self.power, self.power]}),
            ("MALFORMED_REQUEST", {"item_ids": "all"}),
            ("MALFORMED_REQUEST", {"item_id": self.power, "item_ids": [self.leads]}),
            ("NOT_FOUND", {"asset_id": str(uuid4())}),
            ("NOT_FOUND", {"related_deficiency_ids": [str(uuid4())]}),
        ):
            with self.subTest(changes=changes):
                self.refused(code, lambda changes=changes: self.report(**changes))
        self.assertFalse(Deficiency.all_subjects.exists())

    def test_a_retired_asset_takes_no_report(self):
        self.retire()
        self.refused("ASSET_RETIRED", self.report)

    def retire(self):
        assets.retire_equipment_asset(
            asset_id=self.monitor[0],
            revision=1,
            reason="Synthetic",
            **self.context(self.admin),
        )

    def test_the_same_operation_reports_once(self):
        context = self.context(self.crew)
        first, again = (report_asset_problem(**self.values(), **context) for _ in range(2))
        self.assertEqual(first.body, again.body)
        self.assertTrue(again.replayed)
        self.assertEqual(Deficiency.all_subjects.count(), 1)

    def test_asset_problem_changes_publish_an_identifier_only_hint(self):
        with patch("cya.live_updates.publish.publish_asset_update") as publish:
            result = report_asset_problem(**self.values(), **self.context(self.crew))
        publish.assert_called_once_with(
            organization_id=str(self.org.pk),
            asset_id=self.monitor[0],
            event_id=result.body["creation_event_id"],
            kind="problem.changed",
        )

        problem_id = result.body["deficiency_id"]
        with patch("cya.live_updates.publish.publish_asset_update") as publish:
            changed = self.do(commands.assign_deficiency, problem_id, assignee_id=str(self.crew.pk))
        publish.assert_called_once_with(
            organization_id=str(self.org.pk),
            asset_id=self.monitor[0],
            event_id=changed.body["event_id"],
            kind="problem.changed",
        )

    def test_an_assignment_with_a_report_needs_manage_checks(self):
        later = timezone.now() + timedelta(days=1)
        for changes in ({"assignee_id": str(self.crew.pk)}, {"deadline": later}):
            with self.assertRaises(CommandDenied):
                self.report(**changes)
            self.report(self.supervisor, **changes)

    def test_a_report_and_the_retirement_of_its_asset_at_once(self):
        ready = Barrier(2)

        def run(call):
            try:
                ready.wait(timeout=20)
                return call()
            except DeficiencyError as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            report, retired = (
                pool.submit(copy_context().run, run, call) for call in (self.report, self.retire)
            )
            answer = report.result(timeout=60)
            retired.result(timeout=60)
        self.assertEqual(Deficiency.all_subjects.count(), 0 if answer == "ASSET_RETIRED" else 1)
        self.refused("ASSET_RETIRED", self.report)


class AssetProblemStepTests(AssetProblemCommandCase):
    def scope(self, problem_id):
        rows = VerificationScopeRow.objects.filter(deficiency_id=problem_id)
        newest = max(row.scope_revision for row in rows)
        return {
            str(row.asset_item_id): str(row.asset_item_version_id)
            for row in rows
            if row.scope_revision == newest
        }

    def test_a_repair_takes_the_items_as_the_checklist_holds_them_now(self):
        problem_id = self.in_progress(item_ids=[self.power, self.leads])
        version = self.new_version(self.leads)
        self.do(commands.record_correction, problem_id, self.crew)
        self.assertEqual(self.scope(problem_id), {self.leads: version})
        self.assertEqual(self.status(problem_id), "PENDING_VERIFICATION")

    def test_a_repair_with_nothing_left_to_check_is_closed_by_a_manager(self):
        for changes in ({}, {"item_id": self.power}):
            with self.subTest(changes=changes):
                problem_id = self.in_progress(**changes)
                if changes:
                    self.new_version(self.leads)
                self.refused(
                    "EMPTY_SCOPE",
                    lambda p=problem_id: self.do(commands.record_correction, p, self.crew),
                )
                with self.assertRaises(CommandDenied):
                    self.do(closure.close_empty_scope, problem_id, self.crew, explanation="Done")
                self.do(closure.close_empty_scope, problem_id, explanation="Done")
                self.assertEqual(self.status(problem_id), "CLOSED_UNVERIFIABLE")

    def test_a_problem_with_an_item_left_is_not_closed_as_empty(self):
        problem_id = self.in_progress(item_id=self.power)
        with self.assertRaises(DeficiencyError):
            self.do(closure.close_empty_scope, problem_id, explanation="Done")
        self.do(commands.record_correction, problem_id, self.crew)
        with self.assertRaises(CommandDenied):
            self.do(closure.close_administrator, problem_id, explanation="Done")
        self.do(closure.close_administrator, problem_id, self.admin, explanation="Done")
        self.do(closure.reopen_administrator, problem_id, self.admin, explanation="Again")
        self.assertEqual(self.status(problem_id), "OPEN")

    def test_an_added_item_and_a_suspension_name_the_asset_item(self):
        problem_id = self.in_progress(item_id=self.power)
        item = [{"item_id": self.leads}]
        self.do(commands.record_correction, problem_id, self.crew)
        self.refused(
            "ITEM_NOT_IN_CHECKLIST",
            lambda: self.do(
                expansion.expand_scope,
                problem_id,
                explanation="Also",
                items=[{"item_id": self.pump[1][0]["asset_item_id"]}],
            ),
        )
        self.do(expansion.expand_scope, problem_id, explanation="Also", items=item)
        self.do(suspension.suspend_checks, problem_id, explanation="Wait", items=item)
        with self.assertRaises(DeficiencyError):
            self.do(suspension.suspend_checks, problem_id, explanation="Wait", items=item)
        state = suspension.suspension_state(str(self.org.pk), problem_id, about_asset=True)
        [row] = state["suspensions"]
        self.assertEqual(row["item_id"], self.leads)
        self.do(suspension.end_suspension, problem_id, suspension_id=row["suspension_id"])
        ended = CheckSuspension.objects.get(deficiency_id=problem_id, action="END")
        self.assertEqual(str(ended.asset_item_id), self.leads)
        self.assertEqual(set(self.scope(problem_id)), {self.power, self.leads})

    def test_a_stale_page_changes_nothing(self):
        problem_id = self.report()
        seen = self.last(problem_id)
        self.do(dependency.add_progress_note, problem_id, self.crew, note="First")
        self.refused(
            "DEFICIENCY_CHANGED",
            lambda: dependency.add_progress_note(
                deficiency_id=problem_id,
                expected_event_id=seen,
                about_asset=True,
                note="Second",
                **self.context(self.crew),
            ),
        )

    def test_the_history_is_read_for_an_asset_only_when_asked(self):
        problem_id = self.report()
        org = str(self.org.pk)
        for read in (
            service.assignment_state,
            service.extension_state,
            service.dependency_state,
            service.progress_notes,
            service.severity_history,
            suspension.suspension_state,
            acknowledgement.acknowledgement_state,
        ):
            with self.subTest(read=read.__name__):
                read(org, problem_id, about_asset=True)
                with self.assertRaises((DeficiencyError, Deficiency.DoesNotExist)):
                    read(org, problem_id)


class AssetProblemRightsTests(AssetProblemCommandCase):
    """Each action with the group it needs, with only a lower one, and with none (MAZ-6)."""

    def steps(self):
        """(command, its values, the right it needs, the problem's preparation)."""
        later = timezone.now() + timedelta(days=2)
        levels = DeficiencySeverity.objects.filter(organization=self.org)
        item = [{"item_id": self.leads}]
        say = {"explanation": "Synthetic reason"}
        crew = str(self.crew.pk)
        return (
            (dependency.add_progress_note, {"note": "Synthetic"}, CHECK),
            (dependency.enter_dependency, {**say, "follow_up_at": later}, CHECK),
            (commands.record_correction, {}, CHECK),
            (commands.assign_deficiency, {"assignee_id": crew}, MANAGE),
            (commands.set_deadline, {"deadline": later}, MANAGE),
            (commands.regrade_severity, {**say, "severity": levels.last().code}, MANAGE),
            (expansion.expand_scope, {**say, "items": item}, MANAGE),
            (suspension.suspend_checks, {**say, "items": [{"item_id": self.power}]}, MANAGE),
            (
                acknowledgement.acknowledge_escalation,
                {**say, "action_plan": "Synthetic plan", "period_days": 2},
                MANAGE,
            ),
            (closure.close_administrator, say, ADMINISTRATOR),
        )

    def may(self, command, values, actor):
        problem_id = self.in_progress(item_id=self.power)
        if command is commands.assign_deficiency:
            values = {"assignee_id": str(self.supervisor.pk)}
        if command is expansion.expand_scope:
            self.do(commands.record_correction, problem_id, self.crew)
        try:
            self.do(command, problem_id, actor, **values)
        except CommandDenied:
            return False
        return True

    def test_each_action_needs_its_group(self):
        self.groups("SUPPLY_OFFICER", "view")
        actors = {CHECK: self.crew, MANAGE: self.supervisor, ADMINISTRATOR: self.admin}
        order = list(actors)
        for command, values, needed in self.steps():
            for right, actor in {**actors, None: self.officer}.items():
                enough = right is not None and order.index(right) >= order.index(needed)
                with self.subTest(command=command.__name__, right=right):
                    self.assertEqual(self.may(command, values, actor), enough)

    def test_the_groups_decide_and_not_the_role(self):
        self.groups("SUPERVISOR", CHECK)
        problem_id = self.report()
        values = {"assignee_id": str(self.crew.pk)}
        with self.assertRaises(CommandDenied):
            self.do(commands.assign_deficiency, problem_id, self.supervisor, **values)
        self.groups("CREW", CHECK, MANAGE)
        self.do(commands.assign_deficiency, problem_id, self.crew, **values)

    def test_a_category_mark_gives_an_officer_no_right(self):
        for mark in ("supply_related", "vehicle_related"):
            category = self.category(**{mark: True})
            problem_id = self.report(category_id=category)
            with self.subTest(mark=mark), self.assertRaises(CommandDenied):
                self.do(
                    commands.assign_deficiency,
                    problem_id,
                    self.officer,
                    assignee_id=str(self.crew.pk),
                )

    def test_who_may_be_assigned(self):
        self.groups("SUPPLY_OFFICER", "view")
        problem_id = self.report()
        gone = self.make_user("gone")
        gone.active = False
        gone.save(update_fields=["active"])
        for person in (str(self.officer.pk), str(gone.pk), str(uuid4())):
            with self.subTest(person=person):
                self.refused(
                    "INVALID_ASSIGNEE",
                    lambda person=person: self.do(
                        commands.assign_deficiency, problem_id, assignee_id=person
                    ),
                )

    def test_a_vehicle_page_does_not_find_an_assets_problem_and_the_reverse(self):
        theirs = self.report()
        ours = self.on_a_vehicle()
        for problem_id, about_asset in ((theirs, False), (ours, True)):
            with self.subTest(about_asset=about_asset):
                self.refused(
                    "NOT_FOUND",
                    lambda p=problem_id, a=about_asset: dependency.add_progress_note(
                        deficiency_id=p,
                        expected_event_id=self.last(p),
                        about_asset=a,
                        note="Synthetic",
                        **self.context(self.supervisor),
                    ),
                )

    def test_nothing_while_closed_or_without_the_module(self):
        problem_id = self.report()
        org = str(self.org.pk)
        calls = (
            self.report,
            lambda: self.do(dependency.add_progress_note, problem_id, note="Synthetic"),
        )
        events = DeficiencyEvent.objects.count()
        with open_equipment_checks(False):
            for call in calls:
                with self.assertRaises(CommandDenied):
                    call()
        only = frozenset({VEHICLE_CHECKS})
        with test_agency_modules(only), test_agency_modules(only, agency_id=org):
            for call in calls:
                with self.assertRaises(CommandDenied):
                    call()
        self.assertEqual(DeficiencyEvent.objects.count(), events)
        self.assertTrue(AuditEvent.objects.filter(outcome="DENIED").exists())


class AssetProblemLinkTests(AssetProblemCommandCase):
    def link(self, first, second, actor=None, command=commands.add_link, about_asset=True):
        return command(
            deficiency_id=first,
            related_deficiency_id=second,
            about_asset=about_asset,
            **self.context(actor or self.crew),
        )

    def test_an_assets_problem_links_to_another_and_to_a_vehicles(self):
        ours = self.on_a_vehicle()
        mine, other = self.report(), self.report(asset_id=self.pump[0])
        for related in (ours, other):
            self.link(mine, related)
            self.link(mine, related, command=commands.remove_link)
        self.assertEqual(self.status(mine), "OPEN")
        self.report(related_deficiency_ids=[ours, other])

    def test_a_vehicle_page_cannot_link_to_an_assets_problem(self):
        ours = self.on_a_vehicle()
        mine = self.report()
        self.refused("NOT_FOUND", lambda: self.link(ours, mine, about_asset=False))
        self.refused("NOT_FOUND", lambda: self.link(ours, mine))

    def test_a_link_needs_the_right_on_both_sides(self):
        ours = self.on_a_vehicle()
        mine, other = self.report(), self.report()
        only = frozenset({EQUIPMENT_MAINTENANCE})
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            self.link(mine, other)
            with self.assertRaises(CommandDenied):
                self.link(mine, ours)
        self.groups("CREW", "view")
        with self.assertRaises(CommandDenied):
            self.link(mine, ours)


class OtherAgencyTests(AssetProblemCommandCase):
    def test_another_agencys_records_are_unknown_to_every_command(self):
        """The other agency's user may do everything there, so only the agency check refuses."""
        other, stranger = other_agency()
        self.enterContext(test_agency_modules(MODULES, agency_id=str(other.pk)))
        bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
        started = timezone.now() - timedelta(days=1)
        ensure_default_severities(str(other.pk), started)
        ensure_default_categories(str(other.pk), started)

        def there():
            return {**self.context(stranger), "organization_id": str(other.pk)}

        asset_id = assets.create_equipment_asset(
            values={"asset_tag": "OTHER-1", "name": "Synthetic other asset"}, **there()
        ).body["asset_id"]
        category = DeficiencyCategory.objects.filter(organization=other).first()
        values = self.values(asset_id=asset_id, category_id=str(category.stable_category_id))
        theirs = report_asset_problem(**values, **there()).body["deficiency_id"]
        ours = self.report()
        rows = DeficiencyEvent.objects.count()
        monitor = {**values, "asset_id": self.monitor[0]}
        seen = {"about_asset": True, "expected_event_id": self.last(ours)}
        for name, call in {
            "report": lambda: report_asset_problem(**monitor, **there()),
            "note": lambda: dependency.add_progress_note(
                deficiency_id=ours, note="Not ours", **seen, **there()
            ),
            "start": lambda: commands.start_work(deficiency_id=ours, **seen, **there()),
            "link": lambda: self.link_to(theirs, ours, there()),
            "link back": lambda: self.link_to(ours, theirs, self.context(self.crew)),
        }.items():
            with self.subTest(name):
                self.refused("NOT_FOUND", call)
        self.refused(
            "INVALID_ASSIGNEE",
            lambda: self.do(commands.assign_deficiency, ours, assignee_id=str(stranger.pk)),
        )
        self.assertEqual(DeficiencyEvent.objects.count(), rows)

    def link_to(self, first, second, context):
        return commands.add_link(
            deficiency_id=first, related_deficiency_id=second, about_asset=True, **context
        )


class AssetProblemNoticeTests(AssetProblemCommandCase):
    def told(self, event, problem_id=""):
        rows = NotificationOutbox.objects.filter(
            event_type=event, channel="IN_APP", deep_link__contains=problem_id
        )
        return {row.recipient_user_id for row in rows}

    def ids(self, *users):
        return {user.pk for user in users}

    def test_managers_are_the_supervisors_and_no_crew_is_told(self):
        self.report()
        self.assertEqual(
            self.told("equipment_problem.reported"), self.ids(self.supervisor, self.admin)
        )
        self.groups("SUPERVISOR", CHECK)
        later = self.report()
        self.assertEqual(self.told("equipment_problem.reported", later), self.ids(self.admin))
        self.assertFalse(
            NotificationOutbox.objects.filter(event_type__startswith="deficiency.").exists()
        )

    def test_a_notice_leads_to_the_problem_and_names_the_asset(self):
        problem_id = self.report()
        row = NotificationOutbox.objects.filter(channel="IN_APP").first()
        self.assertEqual(row.deep_link, f"/equipment-maintenance/problems/{problem_id}/")
        self.assertEqual(row.payload["asset_id"], self.monitor[0])
        self.assertNotIn("vehicle_id", row.payload)

    def test_no_one_is_told_who_may_no_longer_see_it(self):
        problem_id = self.in_progress()
        later = timezone.now() + timedelta(days=2)
        self.do(commands.set_deadline, problem_id, deadline=later)
        self.assertEqual(self.told("equipment_problem.assigned"), self.ids(self.crew))
        self.groups("CREW")
        self.do(closure.close_administrator, problem_id, self.admin, explanation="Done")
        self.assertEqual(self.told("equipment_problem.administrator_closed"), set())
        row = NotificationOutbox.objects.get(
            event_type="equipment_problem.assigned", channel="IN_APP"
        )
        from cya.equipment_maintenance.facade import still_visible

        self.assertFalse(still_visible(row, self.crew))
        self.assertTrue(still_visible(row, self.supervisor))

    def test_an_extension_tells_the_managers_and_then_the_requester(self):
        problem_id = self.in_progress()
        now = timezone.now()
        first, second = (now + timedelta(days=n) for n in (2, 4))
        self.do(commands.set_deadline, problem_id, deadline=first)
        self.do(
            extensions.request_extension,
            problem_id,
            self.crew,
            proposed_deadline=second,
            reason="Synthetic",
        )
        self.assertEqual(
            self.told("equipment_problem.extension_requested"),
            self.ids(self.supervisor, self.admin),
        )
        self.do(
            extensions.decide_extension,
            problem_id,
            self.admin,
            request_event_id=self.last(problem_id),
            decision="APPROVED",
            explanation="Synthetic",
        )
        self.assertEqual(self.told("equipment_problem.extension_decided"), self.ids(self.crew))
        state = service.extension_state(str(self.org.pk), problem_id, about_asset=True)
        self.assertEqual(state["governing_deadline"], second)

    def test_an_overdue_problem_is_told_once_and_not_of_a_retired_asset(self):
        org = str(self.org.pk)
        soon = timezone.now() + timedelta(hours=1)
        self.report(self.supervisor, deadline=soon, assignee_id=str(self.crew.pk))
        late = timezone.now() + timedelta(hours=2)
        self.assertEqual(overdue.notify_overdue(org, now=late).notified, 0)
        for expected in (1, 0):
            report = overdue.notify_overdue(org, now=late, about_asset=True)
            self.assertEqual((report.notified, report.errors), (expected, 0))
        self.assertIn(self.crew.pk, self.told("equipment_problem.deadline_overdue"))
        self.report(self.supervisor, deadline=soon)
        AssetProblemReportTests.retire(self)
        report = overdue.notify_overdue(org, now=late, about_asset=True)
        self.assertEqual((report.notified, report.skipped, report.errors), (0, 1, 0))

    def test_the_events_are_offered_only_once_equipment_checks_open(self):
        names = {name for name in notification_events(str(self.org.pk)) if "equipment_" in name}
        self.assertIn("equipment_problem.assigned", names)
        self.assertIn("maintenance.equipment_check_alert", names)
        with open_equipment_checks(False):
            closed = notification_events(str(self.org.pk))
        self.assertFalse(
            [n for n in closed if n.startswith(("equipment_problem.", "equipment_asset."))]
        )
        self.assertNotIn("maintenance.equipment_check_alert", closed)
        # Those of the maintenance rules and contracts stay.
        self.assertIn("maintenance.equipment_rule_due", closed)

    def test_each_modules_events_are_offered_to_its_own_agencies(self):
        def offered(*modules):
            with test_agency_modules(set(modules), agency_id=str(self.org.pk)):
                names = notification_events(str(self.org.pk))
            return {name.split(".")[0] for name in names} & {"deficiency", "equipment_problem"}

        self.assertEqual(offered(EQUIPMENT_MAINTENANCE), {"equipment_problem"})
        self.assertEqual(offered(VEHICLE_CHECKS), {"deficiency"})
        both = {"deficiency", "equipment_problem"}
        self.assertEqual(offered(VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE), both)

    def test_the_overdue_job_runs_for_each_module_that_the_agency_has(self):
        def passes(*modules):
            out = StringIO()
            with (
                test_agency_modules(set(modules), agency_id=str(self.org.pk)),
                test_agency_modules(set(modules)),
                patch(f"{COMMAND}.notify_overdue", return_value=overdue.OverdueReport()) as run,
            ):
                call_command("notify_overdue", stdout=out)
            return [call.kwargs["about_asset"] for call in run.call_args_list]

        self.assertEqual(passes(VEHICLE_CHECKS), [False])
        self.assertEqual(passes(EQUIPMENT_MAINTENANCE), [True])
        self.assertEqual(passes(VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE), [False, True])
        with open_equipment_checks(False):
            self.assertEqual(passes(VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE), [False])
            self.assertEqual(passes(EQUIPMENT_MAINTENANCE), [])
