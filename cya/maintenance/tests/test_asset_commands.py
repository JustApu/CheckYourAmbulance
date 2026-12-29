"""Rules, work and files of an asset, by the same commands as a vehicle's (SPEC 19.0.0 §11, #812).

A command works in the module its route belongs to. It finds that module's records only: the
other module's record is the same as an unknown id, also for someone who has every permission in
both (AC-58(3)).
"""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from cya.authorization.custom_roles import assign_custom_role
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.maintenance import assets, files, problems, rules, work
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.models import (
    MaintenanceCompletion,
    MaintenanceFile,
    MaintenanceRule,
    MaintenanceWork,
    MaintenanceWorkDraft,
)
from cya.maintenance.rules import Start, Target
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE, named_subject
from cya.maintenance.tests.test_costs import BILL
from cya.maintenance.tests.test_files import FileStore
from cya.maintenance.tests.test_readings import MI, day
from cya.maintenance.tests.test_rules import OIL, YEARLY
from cya.maintenance.tests.test_work_races import RaceCase
from cya.maintenance.vehicles import ReadingRefused
from cya.maintenance.work import WorkText
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.agency_case import ids, other_agency

COUNTED = Start(date(2026, 1, 1))


class AssetCase(FileStore, RaceCase):
    def setUp(self):
        super().setUp()
        self.technician = self.make_user("technician")
        self.role = self.custom_role("Synthetic equipment technicians")
        assign_custom_role(
            custom_role_id=self.role,
            user_id=str(self.technician.pk),
            assigned=True,
            **self.context(),
        )
        groups = ("view", "record_work", "manage_rules")
        self.set_groups(EQUIPMENT_MAINTENANCE, self.role, *groups)
        self.asset, self.other_asset = self.new_asset("SYN-1"), self.new_asset("SYN-2")

    def new_asset(self, tag):
        return self.do(
            assets.create_equipment_asset,
            actor=self.admin,
            values={"asset_tag": tag, "name": f"Synthetic monitor {tag}"},
        )["asset_id"]

    def tech(self, command, **values):
        return self.do(command, actor=self.technician, **values)

    def on_asset(self, command, **values):
        return self.tech(command, scope=ASSET_SCOPE, **values)

    def asset_rule(self, asset=None, text=YEARLY):
        body = self.tech(rules.create_rule, asset_id=asset or self.asset, text=text, start=COUNTED)
        return body["rules"][0]["rule_id"]

    def equipment_template(self):
        body = self.do(
            rules.create_template, actor=self.admin, module=EQUIPMENT_MAINTENANCE, text=YEARLY
        )
        return body["template_id"]

    def asset_text(self, *rule_ids, **values):
        return WorkText(
            **{
                "kind": "PREVENTIVE",
                "performed_at": day(1, 10),
                "description": "Battery replaced",
                "performed_by": "Station 1",
                "rule_ids": rule_ids,
                **values,
            }
        )

    def asset_work(self, *rule_ids, **values):
        return self.tech(
            work.post_work, asset_id=self.asset, text=self.asset_text(*rule_ids), **values
        )["work_id"]

    def fails(self, code, command, *, actor=None, error=CommandRefused, **values):
        """Refused with this reason, and no receipt was written."""
        before = CommandReceipt.objects.count()
        with self.assertRaises(error) as caught:
            self.do(command, actor=actor or self.technician, **values)
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual(CommandReceipt.objects.count(), before)
        return caught.exception


class AssetCommandTests(AssetCase):
    def test_a_rule_of_an_asset_lives_as_one_of_a_vehicle_does(self):
        body = self.tech(rules.create_rule, asset_id=self.asset, text=YEARLY, start=COUNTED)
        (made,) = body["rules"]
        self.assertEqual(made, {"rule_id": made["rule_id"], "asset_id": self.asset})
        rule_id = made["rule_id"]
        named = {"rule_id": rule_id, "text": YEARLY}
        later = Start(date(2026, 2, 1))
        self.on_asset(rules.change_rule, **named, start=later, expected_revision=1)
        self.on_asset(rules.end_rule, rule_id=rule_id, expected_revision=2, reason="Replaced")
        self.on_asset(rules.restart_rule, **named, start=COUNTED, expected_revision=3)
        version = rules.current_version(str(self.org.pk), rule_id, ASSET_SCOPE)
        self.assertEqual((version.revision, version.event, version.active), (4, "RESTARTED", True))
        self.assertEqual(version.rule.asset_id, self.asset)
        self.assertIsNone(version.rule.vehicle_id)
        event = AuditEvent.objects.get(command__command_type=rules.RULE_RESTART)
        self.assertEqual(event.new_snapshot["values"]["asset_id"], self.asset)
        self.assertNotIn("vehicle_id", event.new_snapshot["values"])

    def test_a_template_gives_each_asset_a_rule_or_none(self):
        key = self.equipment_template()
        applied = {"template_id": key, "expected_revision": 1}
        unknown = str(uuid4())
        targets = [Target(self.other_asset, COUNTED), Target(self.asset, COUNTED)]
        refusal = self.fails(
            "ASSET_NOT_FOUND",
            rules.apply_template,
            scope=ASSET_SCOPE,
            **applied,
            targets=[*targets, Target(unknown, COUNTED)],
        )
        self.assertEqual(refusal.targets, {unknown: "ASSET_NOT_FOUND"})
        self.assertFalse(MaintenanceRule.objects.filter(asset_id__isnull=False).exists())
        body = self.on_asset(rules.apply_template, **applied, targets=targets)
        self.assertEqual(
            {rule["asset_id"] for rule in body["rules"]}, {self.asset, self.other_asset}
        )
        # Each module has its own templates: the other's is an unknown one.
        self.fails(
            "TEMPLATE_NOT_FOUND",
            rules.apply_template,
            actor=self.officer,
            **applied,
            targets=[Target(str(self.medic1.pk), COUNTED)],
        )

    def test_an_asset_has_no_usage_and_no_readings(self):
        self.fails("TIME_ONLY", rules.create_rule, asset_id=self.asset, text=OIL, start=COUNTED)
        for command in (work.save_draft, work.post_work):
            for reading in ({"odometer": (Decimal(5), MI)}, {"hours": Decimal(5)}):
                with self.subTest(command=command.__name__, reading=reading):
                    self.not_done(  # and no reading was written
                        "TIME_ONLY",
                        self.tech,
                        command,
                        field="readings",
                        error=ReadingRefused,
                        asset_id=self.asset,
                        text=self.asset_text(readings=reading),
                    )
        work_id = self.asset_work()
        self.not_done(
            "TIME_ONLY",
            self.on_asset,
            work.correct_work,
            error=ReadingRefused,
            work_id=work_id,
            expected_revision=1,
            reason="x",
            text=self.asset_text(readings={"hours": Decimal(5)}),
        )

    def test_work_of_an_asset_from_draft_to_void(self):
        own, other = self.asset_rule(), self.asset_rule(self.other_asset)
        for foreign in (other, self.oil):
            self.fails(
                "RULE_NOT_FOUND",
                work.save_draft,
                asset_id=self.asset,
                text=self.asset_text(foreign),
            )
        draft = self.tech(work.save_draft, asset_id=self.asset, text=self.asset_text(own))
        saved = {"draft_id": draft["draft_id"], "expected_revision": 1}
        self.fails(
            "DRAFT_NOT_FOUND",
            work.post_work,
            asset_id=self.other_asset,
            text=self.asset_text(),
            **saved,
        )
        work_id = self.tech(
            work.post_work, asset_id=self.asset, text=self.asset_text(own), **saved
        )["work_id"]
        self.assertEqual(MaintenanceCompletion.objects.get().rule_id, own)
        self.assertEqual(MaintenanceWorkDraft.objects.get().state, "POSTED")
        named = {"work_id": work_id, "reason": "Wrong battery"}
        self.fails(
            "RULE_NOT_FOUND",
            work.correct_work,
            scope=ASSET_SCOPE,
            expected_revision=1,
            text=self.asset_text(other),
            **named,
        )
        self.on_asset(work.correct_work, expected_revision=1, text=self.asset_text(), **named)
        self.on_asset(work.void_work, expected_revision=2, **named)
        version = work.current_work(str(self.org.pk), work_id, ASSET_SCOPE)
        self.assertEqual((version.revision, version.event), (3, "VOIDED"))
        self.assertEqual(version.work.asset_id, self.asset)
        listed = work.newest_versions(str(self.org.pk), ASSET_SCOPE)
        self.assertEqual([str(row.work_id) for row in listed], [work_id])
        self.assertFalse(work.newest_versions(str(self.org.pk)).exists())

    def test_costs_need_the_group_of_the_records_own_module(self):
        """Costs of vehicles do not open costs of equipment (MCS-2)."""
        self.set_groups(VEHICLE_MAINTENANCE, self.role, "view", "record_work", "costs")
        draft = {"asset_id": self.asset, "text": self.asset_text(), "costs": BILL}
        with self.assertRaises(CommandDenied):
            self.tech(work.save_draft, **draft)
        self.set_groups(EQUIPMENT_MAINTENANCE, self.role, "view", "record_work", "costs")
        self.tech(work.save_draft, **draft)

    def test_an_asset_out_of_use_still_gets_past_records(self):
        rule_id = self.asset_rule()
        self.do(
            assets.retire_equipment_asset,
            actor=self.admin,
            asset_id=self.asset,
            revision=1,
            reason="Worn out",
        )
        (row,) = assets.asset_subjects(str(self.org.pk), [self.asset])
        self.assertFalse(row.active)
        self.asset_work(rule_id)
        self.on_asset(rules.end_rule, rule_id=rule_id, expected_revision=1, reason="Retired")

    def test_each_scope_lists_its_own_subjects(self):
        self.do(
            assets.retire_equipment_asset,
            actor=self.admin,
            asset_id=self.asset,
            revision=1,
            reason="Worn out",
        )
        listed = ASSET_SCOPE.subjects(str(self.org.pk))
        self.assertEqual(
            [(row.pk, row.display_name, row.active) for row in listed],
            [
                (self.asset, "SYN-1 — Synthetic monitor SYN-1", False),
                (self.other_asset, "SYN-2 — Synthetic monitor SYN-2", True),
            ],
        )
        in_use = ASSET_SCOPE.subjects(str(self.org.pk), active_only=True)
        self.assertEqual([row.pk for row in in_use], [self.other_asset])
        vehicle = str(self.medic1.pk)
        self.assertEqual(ASSET_SCOPE.subjects(str(self.org.pk), [vehicle]), [])
        self.assertEqual(VEHICLE_SCOPE.subjects(str(self.org.pk), [self.asset]), [])

    def test_a_command_names_one_subject(self):
        vehicle, asset = str(self.medic1.pk), self.asset
        self.assertEqual(named_subject(vehicle, None), (VEHICLE_SCOPE, vehicle))
        self.assertEqual(named_subject(None, asset), (ASSET_SCOPE, asset))
        for both in ((None, None), (vehicle, asset)):
            with self.subTest(both=both), self.assertRaises(ValueError):
                named_subject(*both)

    def test_another_agencys_asset_is_unknown(self):
        other, other_admin = other_agency()
        with test_agency_modules(
            {EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE}, agency_id=str(other.pk)
        ):
            bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
            foreign = assets.create_equipment_asset(
                values={"asset_tag": "SYN-1", "name": "Synthetic other monitor"},
                organization_id=str(other.pk),
                actor_id=str(other_admin.pk),
                **ids(),
            ).body["asset_id"]
        self.assertEqual(assets.asset_subjects(str(self.org.pk), [foreign], lock=False), [])
        named = {"asset_id": foreign}
        self.fails("ASSET_NOT_FOUND", rules.create_rule, **named, text=YEARLY, start=COUNTED)
        self.fails("ASSET_NOT_FOUND", work.save_draft, **named, text=self.asset_text())
        self.fails("ASSET_NOT_FOUND", work.post_work, **named, text=self.asset_text())


class ModuleBoundaryTests(AssetCase):
    """Each command with a record of the other module, by someone who may do all in both."""

    def setUp(self):
        super().setUp()
        self.vehicle_work = self.post(self.text())["work_id"]
        self.vehicle_draft = self.drafted()
        self.vehicle_file = self.attach(work_id=self.vehicle_work)
        self.own_rule = self.asset_rule()
        self.own_work = self.asset_work()
        self.own_draft = self.tech(work.save_draft, asset_id=self.asset, text=self.asset_text())[
            "draft_id"
        ]
        self.own_file = self.on_asset(files.add_file, **self.uploaded(work_id=self.own_work))[
            "file_id"
        ]

    def commands(self, rule_id, work_id, draft_id, file_id):
        once = {"expected_revision": 1}
        say = {"reason": "Synthetic reason"}
        text = {"text": self.asset_text()}
        counted = {"text": YEARLY, "start": Start(date(2026, 3, 1))}
        return (
            ("RULE_NOT_FOUND", rules.change_rule, {"rule_id": rule_id, **once, **counted}),
            ("RULE_NOT_FOUND", rules.end_rule, {"rule_id": rule_id, **once, **say}),
            ("RULE_NOT_FOUND", rules.restart_rule, {"rule_id": rule_id, **once, **counted}),
            ("WORK_NOT_FOUND", work.correct_work, {"work_id": work_id, **once, **say, **text}),
            ("WORK_NOT_FOUND", work.void_work, {"work_id": work_id, **once, **say}),
            ("DRAFT_NOT_FOUND", work.cancel_draft, {"draft_id": draft_id, **once}),
            ("WORK_NOT_FOUND", files.add_file, self.uploaded(work_id=work_id)),
            ("DRAFT_NOT_FOUND", files.add_file, self.uploaded(draft_id=draft_id)),
            ("FILE_NOT_FOUND", files.mark_file, {"file_id": file_id, "invoice": True}),
            ("FILE_NOT_FOUND", files.remove_file, {"file_id": file_id, **say}),
            ("FILE_NOT_FOUND", files.purge_file, {"file_id": file_id, **say}),
        )

    def test_the_other_modules_record_is_an_unknown_one(self):
        unknown = [str(uuid4()) for _ in range(4)]
        vehicle = (self.oil, self.vehicle_work, self.vehicle_draft, self.vehicle_file)
        own = (self.own_rule, self.own_work, self.own_draft, self.own_file)
        for scope, record_ids in (
            (ASSET_SCOPE, vehicle),
            (ASSET_SCOPE, unknown),
            (VEHICLE_SCOPE, own),
            (VEHICLE_SCOPE, unknown),
        ):
            for code, command, values in self.commands(*record_ids):
                with self.subTest(module=scope.module, command=command.__name__):
                    self.fails(code, command, actor=self.admin, scope=scope, **values)

    def test_a_draft_is_saved_and_posted_only_with_its_own_kind(self):
        saved = {"text": self.asset_text(), "expected_revision": 1}
        for command in (work.save_draft, work.post_work):
            for named, draft_id in (
                ({"asset_id": self.asset}, self.vehicle_draft),
                ({"vehicle_id": str(self.medic1.pk)}, self.own_draft),
            ):
                with self.subTest(command=command.__name__, named=named):
                    self.fails(
                        "DRAFT_NOT_FOUND",
                        command,
                        actor=self.admin,
                        draft_id=draft_id,
                        **named,
                        **saved,
                    )

    def test_permission_is_checked_before_the_record_is_looked_for(self):
        """Someone of one module learns nothing of the other's ids: refused before a lookup."""
        for scope, actor in ((ASSET_SCOPE, self.officer), (VEHICLE_SCOPE, self.technician)):
            for record_ids in (
                (self.own_rule, self.own_work, self.own_draft, self.own_file),
                [str(uuid4()) for _ in range(4)],
            ):
                for _code, command, values in self.commands(*record_ids):
                    with (
                        self.subTest(module=scope.module, command=command.__name__),
                        self.assertRaises(CommandDenied),
                    ):
                        self.do(command, actor=actor, scope=scope, **values)

    def test_a_repeated_operation_is_not_answered_from_the_other_module(self):
        for command, values in (
            (work.void_work, {"work_id": self.own_work, "expected_revision": 1, "reason": "x"}),
            (rules.end_rule, {"rule_id": self.own_rule, "expected_revision": 1, "reason": "x"}),
            (files.mark_file, {"file_id": self.own_file, "invoice": True}),
        ):
            with self.subTest(command=command.__name__):
                repeat = {**self.context(self.admin), **values}
                first = command(scope=ASSET_SCOPE, **repeat)
                self.assertEqual(command(scope=ASSET_SCOPE, **repeat).body, first.body)
                other = command(scope=VEHICLE_SCOPE, **repeat)
                self.assertTrue(other.operation_reused)
                self.assertFalse(command(scope=ASSET_SCOPE, **repeat).operation_reused)

    def test_the_vehicles_module_does_not_find_an_assets_work_to_link(self):
        self.fails(
            "WORK_NOT_FOUND",
            problems.link_problem,
            actor=self.admin,
            work_id=self.own_work,
            problem_id=str(uuid4()),
        )

    def test_a_file_is_found_in_its_own_module_also_from_a_posted_draft(self):
        file_id = self.on_asset(files.add_file, **self.uploaded(draft_id=self.own_draft))["file_id"]
        self.tech(
            work.post_work,
            asset_id=self.asset,
            text=self.asset_text(),
            draft_id=self.own_draft,
            expected_revision=1,
        )
        self.assertIsNone(files.file_state(self.org_id, file_id))
        self.assertIsNotNone(files.file_state(self.org_id, file_id, ASSET_SCOPE))
        self.on_asset(files.remove_file, file_id=file_id, reason="Wrong asset")
        self.on_asset(files.add_file, **self.uploaded(work_id=self.own_work))
        self.assertEqual(MaintenanceFile.objects.count(), 4)


class ModuleProfileTests(AssetCase):
    """The commands with each maintenance module next to Ambulance checks and Inventory."""

    def test_equipment_maintenance_with_ambulance_checks_and_inventory(self):
        self.with_modules(VEHICLE_CHECKS, INVENTORY, EQUIPMENT_MAINTENANCE)
        rule_id = self.asset_rule()
        work_id = self.asset_work(rule_id)
        self.on_asset(files.add_file, **self.uploaded(work_id=work_id))
        with self.assertRaises(CommandDenied):
            self.post(self.text())

    def test_vehicle_maintenance_with_ambulance_checks_and_inventory(self):
        self.with_modules(VEHICLE_CHECKS, INVENTORY, VEHICLE_MAINTENANCE)
        self.attach(work_id=self.post(self.text())["work_id"])
        with self.assertRaises(CommandDenied):
            self.asset_work()


class AssetRaceTests(AssetCase):
    def test_work_is_posted_while_the_asset_is_retired(self):
        """Both hold the asset's row, so one waits for the other and neither is lost."""
        answers = self.together(
            (
                work.post_work,
                {
                    "actor_id": str(self.technician.pk),
                    "asset_id": self.asset,
                    "text": self.asset_text(),
                },
            ),
            (
                assets.retire_equipment_asset,
                {
                    "actor_id": str(self.admin.pk),
                    "asset_id": self.asset,
                    "revision": 1,
                    "reason": "Worn out",
                },
            ),
        )
        self.assertFalse([one for one in answers if isinstance(one, str)])
        self.assertEqual(MaintenanceWork.objects.filter(asset_id=self.asset).count(), 1)
        self.assertFalse(assets.asset_subjects(str(self.org.pk), [self.asset])[0].active)

    def test_one_rule_of_an_asset_changed_twice(self):
        values = {
            "actor_id": str(self.technician.pk),
            "rule_id": self.asset_rule(),
            "expected_revision": 1,
            "reason": "Replaced",
            "scope": ASSET_SCOPE,
        }
        self.one_wins(
            self.together((rules.end_rule, values), (rules.end_rule, values)), "STALE_RULE"
        )

    def test_two_templates_applied_to_the_same_assets_in_opposite_order(self):
        """The rows are taken in the order of their ids, so the two cannot block each other."""
        key = self.equipment_template()
        values = {
            "actor_id": str(self.technician.pk),
            "template_id": key,
            "expected_revision": 1,
            "scope": ASSET_SCOPE,
        }
        targets = [Target(self.asset, COUNTED), Target(self.other_asset, COUNTED)]
        answers = self.together(
            (rules.apply_template, {**values, "targets": targets}),
            (rules.apply_template, {**values, "targets": targets[::-1]}),
        )
        self.assertFalse([one for one in answers if isinstance(one, str)])
        self.assertEqual(MaintenanceRule.objects.filter(asset_id__isnull=False).count(), 4)
