"""Templates, rules, margins and the due list (SPEC 19.0.0 MRL-1 to MRL-8, MDUE-1 to MDUE-6)."""

import threading
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest import skipUnless
from uuid import uuid4

from django.db import DatabaseError, connection, connections, transaction
from django.test.utils import CaptureQueriesContext

from cya.accounts.models import Organization
from cya.checklists.models import Vehicle
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.maintenance import rules
from cya.maintenance.due_list import current_versions, due_items, vehicle_items
from cya.maintenance.models import (
    MaintenanceRule,
    MaintenanceRuleVersion,
    MaintenanceSetting,
    MaintenanceTemplate,
)
from cya.maintenance.rules import Margins, RuleRefused, RuleText, Start, Target
from cya.maintenance.tests.test_grants import BOTH, GrantCase
from cya.odometer.commands import record_odometer
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.installed import installed

OIL = RuleText(
    name="Oil and filter",
    time_amount=6,
    time_unit="months",
    distance_amount=Decimal("5000"),
    distance_unit="mi",
)
YEARLY = RuleText(name="Annual service", time_amount=1, time_unit="years")
START = Start(date(2026, 1, 31))


# A run of Ambulance checks alone has no maintenance module and no key to the vehicle.
@skipUnless(installed(VEHICLE_MAINTENANCE), "needs the vehicle_maintenance module")
class RuleCase(GrantCase):
    def setUp(self):
        super().setUp()
        self.officer = self.make_user("officer")
        self.grant(self.officer, "VEHICLE_OFFICER")
        self.medic1, self.medic2 = self.vehicle("Medic 1"), self.vehicle("Medic 2")

    def vehicle(self, name, organization=None, **values):
        return Vehicle.objects.create(
            organization=organization or self.org, display_name=name, **values
        )

    def reading(self, vehicle, value, unit="mi", engine_hours=None, actor=None, **values):
        modules = {*BOTH, VEHICLE_CHECKS}
        with (
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=str(self.org.pk)),
        ):
            return record_odometer(
                vehicle_id=str(vehicle.pk),
                value=value,
                unit=unit,
                engine_hours=engine_hours,
                **values,
                **self.context(actor or self.crew),
            )

    def do(self, command, *, actor=None, **values):
        return command(**values, **self.context(actor or self.officer)).body

    def template(self, text=OIL, module=VEHICLE_MAINTENANCE, actor=None):
        return self.do(rules.create_template, module=module, text=text, actor=actor)["template_id"]

    def rule(self, text=OIL, start=START, vehicle=None):
        vehicle_id = str((vehicle or self.medic1).pk)
        body = self.do(rules.create_rule, vehicle_id=vehicle_id, text=text, start=start)
        return body["rules"][0]["rule_id"]

    def refused(self, code, command, *, actor=None, **values):
        before = CommandReceipt.objects.count()
        with self.assertRaises(RuleRefused) as caught:
            self.do(command, actor=actor, **values)
        self.assertEqual(caught.exception.reason_code, code)
        self.assertEqual(CommandReceipt.objects.count(), before)
        return caught.exception

    def current(self, rule_id):
        return rules.current_version(str(self.org.pk), rule_id)


class TemplateTests(RuleCase):
    def apply(self, template_id, *targets, revision=1):
        return self.do(
            rules.apply_template,
            template_id=template_id,
            expected_revision=revision,
            targets=targets,
        )

    def test_applying_gives_each_vehicle_its_own_rule_that_never_follows_the_template(self):
        """MRL-1."""
        key = self.template()
        body = self.apply(
            key,
            Target(str(self.medic1.pk), START),
            Target(str(self.medic2.pk), Start(date(2026, 3, 1), odometer=Decimal("41000.5"))),
        )
        self.assertEqual(len(body["rules"]), 2)
        versions = {v.rule.vehicle_id: v for v in current_versions(str(self.org.pk))}
        second = versions[str(self.medic2.pk)]
        self.assertEqual(
            (second.start_on, second.start_odometer, second.start_odometer_unit),
            (date(2026, 3, 1), Decimal("41000.5"), "mi"),
        )
        self.assertEqual(second.source_template.template_key, key)
        self.assertEqual(rules.text_of(second), rules.clean_text(VEHICLE_MAINTENANCE, OIL))
        self.do(
            rules.change_template,
            module=VEHICLE_MAINTENANCE,
            template_id=key,
            expected_revision=1,
            text=replace(OIL, distance_amount=Decimal("7500")),
        )
        self.do(
            rules.change_rule,
            rule_id=second.rule_id,
            expected_revision=1,
            text=replace(OIL, distance_amount=Decimal("3000")),
            start=START,
        )
        amounts = {v.rule.vehicle_id: v.distance_amount for v in current_versions(str(self.org.pk))}
        self.assertEqual(
            amounts, {str(self.medic1.pk): Decimal("5000"), str(self.medic2.pk): Decimal("3000")}
        )
        template = rules.current_template(str(self.org.pk), VEHICLE_MAINTENANCE, key)
        self.assertEqual((template.revision, template.distance_amount), (2, Decimal("7500")))

    def test_a_vehicle_in_the_other_unit_needs_its_interval_in_that_unit(self):
        """MRL-3: never a silent conversion; nothing is applied until every vehicle is right."""
        self.reading(self.medic2, 80000, unit="km")
        key, one, two = self.template(), str(self.medic1.pk), str(self.medic2.pk)
        values = {"template_id": key, "expected_revision": 1}
        refusal = self.refused(
            "VEHICLE_UNIT",
            rules.apply_template,
            targets=(Target(one, START), Target(two, START)),
            **values,
        )
        self.assertEqual(refusal.targets, {two: "VEHICLE_UNIT"})
        self.assertFalse(MaintenanceRule.objects.exists())
        self.apply(
            key,
            Target(one, START),
            Target(two, START, distance_amount=Decimal("8000"), distance_unit="km"),
        )
        self.assertEqual(
            {
                v.rule.vehicle_id: (v.distance_amount, v.distance_unit)
                for v in current_versions(str(self.org.pk))
            },
            {one: (Decimal("5000"), "mi"), two: (Decimal("8000"), "km")},
        )

    def test_a_refusal_names_every_vehicle_it_is_about(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = str(self.vehicle("Foreign", other).pk)
        self.reading(self.medic2, 80000, unit="km")
        missing = str(uuid4())
        refusal = self.refused(
            "TARGETS_REFUSED",
            rules.apply_template,
            template_id=self.template(),
            expected_revision=1,
            targets=[
                Target(vehicle_id, START)
                for vehicle_id in (str(self.medic1.pk), str(self.medic2.pk), foreign, missing)
            ],
        )
        self.assertEqual(
            refusal.targets,
            {
                str(self.medic2.pk): "VEHICLE_UNIT",
                foreign: "VEHICLE_NOT_FOUND",
                missing: "VEHICLE_NOT_FOUND",
            },
        )
        self.assertFalse(MaintenanceRule.objects.exists())

    def test_a_stale_inactive_or_unknown_template_is_refused(self):
        key = self.template()
        target = [Target(str(self.medic1.pk), START)]
        change = {"module": VEHICLE_MAINTENANCE, "template_id": key}
        self.do(rules.set_template_active, expected_revision=1, active=False, **change)
        for code, template_id, revision in (
            ("STALE_TEMPLATE", key, 1),
            ("TEMPLATE_INACTIVE", key, 2),
            ("TEMPLATE_NOT_FOUND", str(uuid4()), 1),
            ("TEMPLATE_NOT_FOUND", self.template(YEARLY, EQUIPMENT_MAINTENANCE, self.admin), 1),
        ):
            with self.subTest(code=code):
                self.refused(
                    code,
                    rules.apply_template,
                    template_id=template_id,
                    expected_revision=revision,
                    targets=target,
                )
        self.refused(
            "STALE_TEMPLATE", rules.change_template, expected_revision=1, text=YEARLY, **change
        )
        self.refused("NO_CHANGE", rules.change_template, expected_revision=2, text=OIL, **change)
        self.refused(
            "NO_CHANGE", rules.set_template_active, expected_revision=2, active=False, **change
        )
        self.do(rules.set_template_active, expected_revision=2, active=True, **change)
        self.apply(key, *target, revision=3)

    def test_the_number_of_targets_is_limited_and_none_is_named_twice(self):
        key, target = self.template(), Target(str(self.medic1.pk), START)
        many = [Target(str(uuid4()), START) for _ in range(rules.MAX_TARGETS + 1)]
        for code, targets in (
            ("TARGET_COUNT", ()),
            ("TARGET_COUNT", many),
            ("INVALID_RULE", (target, target)),
        ):
            with self.subTest(code=code):
                self.refused(
                    code,
                    rules.apply_template,
                    template_id=key,
                    expected_revision=1,
                    targets=targets,
                )

    def test_equipment_templates_have_a_time_interval_only(self):
        """MRL-2."""
        self.refused(
            "TIME_ONLY",
            rules.create_template,
            module=EQUIPMENT_MAINTENANCE,
            text=OIL,
            actor=self.admin,
        )
        self.template(YEARLY, EQUIPMENT_MAINTENANCE, self.admin)


class RuleTests(RuleCase):
    def test_a_rule_is_changed_ended_and_restarted_and_keeps_its_history(self):
        """MRL-7."""
        rule_id = self.rule()
        at = {"rule_id": rule_id}
        again = replace(OIL, name="Oil")
        self.do(rules.change_rule, expected_revision=1, text=again, start=START, **at)
        self.do(rules.end_rule, expected_revision=2, reason="Sold the pump", **at)
        for command, values in (
            (rules.change_rule, {"text": OIL, "start": START}),
            (rules.end_rule, {"reason": "Again"}),
        ):
            self.refused("RULE_ENDED", command, expected_revision=3, **values, **at)
        self.do(
            rules.restart_rule, expected_revision=3, text=OIL, start=Start(date(2026, 6, 1)), **at
        )
        self.refused(
            "RULE_ACTIVE", rules.restart_rule, expected_revision=4, text=OIL, start=START, **at
        )
        rows = MaintenanceRuleVersion.objects.filter(rule_id=rule_id).order_by("revision")
        self.assertEqual(
            list(rows.values_list("revision", "event", "active", "reason")),
            [
                (1, "CREATED", True, None),
                (2, "CHANGED", True, None),
                (3, "ENDED", False, "Sold the pump"),
                (4, "RESTARTED", True, None),
            ],
        )
        self.assertEqual({row.actor_user_id for row in rows}, {self.officer.pk})
        self.assertEqual(self.current(rule_id).start_on, date(2026, 6, 1))

    def test_history_cannot_be_rewritten(self):
        self.rule()
        self.template()
        self.do(
            rules.set_margins,
            module=EQUIPMENT_MAINTENANCE,
            expected_revision=0,
            margins=Margins(14),
            actor=self.admin,
        )
        for model in (
            MaintenanceRule,
            MaintenanceRuleVersion,
            MaintenanceTemplate,
            MaintenanceSetting,
        ):
            row = model.objects.get()
            for change in (
                lambda row=row: type(row).objects.filter(pk=row.pk).update(recorded_at=self.now),
                row.delete,
            ):
                with (
                    self.subTest(model=model.__name__),
                    self.assertRaises(DatabaseError),
                    transaction.atomic(),
                ):
                    change()

    def test_the_database_refuses_a_version_no_command_could_write(self):
        version = self.current(self.rule())
        fields = {f.attname: getattr(version, f.attname) for f in version._meta.concrete_fields} | {
            "revision": 2,
            "event": "CHANGED",
        }
        for change in (
            {},  # its receipt is of another command
            {"revision": 3},
            {"event": "RESTARTED"},
            {"time_amount": None},
            {"distance_unit": "h"},
            {"distance_margin": Decimal("5000")},
            {"start_odometer": Decimal("5")},
            {"actor_user_id": self.admin.pk},
        ):
            with (
                self.subTest(change=change),
                self.assertRaises(DatabaseError),
                transaction.atomic(),
            ):
                MaintenanceRuleVersion.objects.create(**{**fields, "id": str(uuid4()), **change})

    def test_wrong_input_names_its_field(self):
        cases = (
            ("INVALID_RULE", "name", {"name": " "}),
            ("INVALID_RULE", "name", {"name": "x" * 121}),
            ("INVALID_RULE", "time_amount", {"time_amount": 0}),
            ("INVALID_RULE", "time_amount", {"time_amount": True}),
            ("INVALID_RULE", "time_amount", {"time_amount": 1201}),
            ("INVALID_RULE", "time_unit", {"time_unit": "hours"}),
            ("INVALID_RULE", "time_unit", {"time_unit": []}),
            ("INVALID_RULE", "time_amount", {"time_amount": None}),
            ("INVALID_RULE", "distance_unit", {"distance_unit": None}),
            ("INVALID_RULE", "distance_unit", {"distance_unit": []}),
            ("INVALID_RULE", "distance_amount", {"distance_amount": Decimal("0")}),
            ("INVALID_RULE", "distance_amount", {"distance_amount": Decimal("1.25")}),
            ("INVALID_RULE", "distance_amount", {"distance_amount": Decimal("NaN")}),
            ("INVALID_RULE", "distance_amount", {"distance_amount": Decimal("1e40")}),
            ("INVALID_RULE", "hours_amount", {"hours_margin": Decimal("5")}),
            ("MARGIN_TOO_LONG", "distance_margin", {"distance_margin": Decimal("5000")}),
            ("MARGIN_TOO_LONG", "time_margin_days", {"time_amount": 1, "time_margin_days": 28}),
            (
                "INVALID_RULE",
                "fixed_calendar",
                {"time_amount": None, "time_unit": None, "fixed_calendar": True},
            ),
        )
        for code, field, change in cases:
            with self.subTest(change=change):
                refusal = self.refused(
                    code,
                    rules.create_rule,
                    vehicle_id=str(self.medic1.pk),
                    text=replace(OIL, **change),
                    start=START,
                )
                self.assertEqual(refusal.field, field)
        self.refused(
            "NO_INTERVAL",
            rules.create_rule,
            vehicle_id=str(self.medic1.pk),
            text=RuleText("Nothing"),
            start=START,
        )
        self.rule(replace(OIL, time_amount=1, time_margin_days=27))

    def test_every_argument_of_the_wrong_type_is_refused_before_anything_is_written(self):
        """Pages send text and numbers they parsed; any other caller gets a refusal, not a crash."""
        rule_id, key, medic = self.rule(), self.template(), str(self.medic1.pk)
        ended = self.rule(YEARLY)
        self.do(rules.end_rule, rule_id=ended, expected_revision=1, reason="Synthetic")
        vehicle = {"module": VEHICLE_MAINTENANCE}
        rule = {"rule_id": rule_id, "expected_revision": 1}
        template = {"template_id": key, "expected_revision": 1}
        content = {"text": YEARLY, "start": START}
        commands = (
            (rules.create_rule, {"vehicle_id": medic, **content}),
            (rules.change_rule, {**rule, **content}),
            (rules.end_rule, {**rule, "reason": "No"}),
            (
                rules.restart_rule,
                {"rule_id": ended, "expected_revision": 2, **content, "reason": "Back"},
            ),
            (rules.create_template, {**vehicle, "text": YEARLY}),
            (rules.change_template, {**vehicle, **template, "text": YEARLY}),
            (
                rules.set_template_active,
                {**vehicle, **template, "active": False, "reason": "No"},
            ),
            (rules.apply_template, {**template, "targets": [Target(medic, START)]}),
            (
                rules.set_margins,
                {
                    **vehicle,
                    "expected_revision": 0,
                    "margins": replace(
                        rules.starting_margins(VEHICLE_MAINTENANCE), time_margin_days=14
                    ),
                },
            ),
        )
        wrong = (True, 1.0, "1", [], {}, {1}, object())
        for command, values in commands:
            for name, right in values.items():
                if name.endswith("_id"):
                    continue  # canonical_id refuses these in every command
                for value in (*wrong, None):
                    if (
                        type(value) is type(right)
                        or (name == "reason" and value is None and command is not rules.end_rule)
                        or (name == "reason" and isinstance(value, str))
                    ):
                        continue
                    with self.subTest(command=command.__name__, name=name, value=repr(value)):
                        self.refused("INVALID_RULE", command, **{**values, name: value})
        targets = (
            None,
            medic,
            Target(medic, None),
            Target(medic, Start("2026-01-31")),
            Target(medic, Start(START.on, odometer=5)),
            Target(medic, START, distance_amount=5, distance_unit="km"),
            Target(medic, START, distance_amount=Decimal("5"), distance_unit={"km"}),
        )
        for target in targets:
            with self.subTest(target=repr(target)):
                self.refused("INVALID_RULE", rules.apply_template, **template, targets=[target])
        # The same commands with the right types all succeed.
        for command, values in commands:
            with self.subTest(command=command.__name__, right=True):
                if command in (rules.end_rule, rules.set_template_active):
                    values = {**values, "expected_revision": 2}
                if command is rules.apply_template:
                    values = {**values, "template_id": self.template()}
                self.do(command, **values)

    def test_a_starting_reading_needs_its_interval_and_a_day_that_has_come(self):
        """MRL-4."""
        later = date(2199, 1, 1)
        for code, text, start in (
            ("INVALID_RULE", YEARLY, Start(START.on, odometer=Decimal("5"))),
            ("INVALID_RULE", OIL, Start(START.on, hours=Decimal("5"))),
            ("INVALID_RULE", OIL, Start(START.on, odometer=Decimal("-1"))),
            ("INVALID_RULE", OIL, Start(date(1899, 1, 1))),
            ("READING_IN_FUTURE", OIL, Start(later, odometer=Decimal("5"))),
        ):
            with self.subTest(start=start):
                self.refused(
                    code,
                    rules.create_rule,
                    vehicle_id=str(self.medic1.pk),
                    text=text,
                    start=start,
                )
        self.rule(start=Start(later))

    def test_only_holders_of_manage_rules_change_anything(self):
        """MAZ-1, MAZ-4: refused by the server and audited."""
        rule_id, key = self.rule(), self.template()
        vehicle = {"module": VEHICLE_MAINTENANCE}
        commands = (
            (rules.create_rule, {"vehicle_id": str(self.medic1.pk), "text": OIL, "start": START}),
            (
                rules.change_rule,
                {"rule_id": rule_id, "expected_revision": 1, "text": YEARLY, "start": START},
            ),
            (rules.end_rule, {"rule_id": rule_id, "expected_revision": 1, "reason": "No"}),
            (
                rules.restart_rule,
                {"rule_id": rule_id, "expected_revision": 1, "text": OIL, "start": START},
            ),
            (rules.create_template, {"text": OIL, **vehicle}),
            (
                rules.change_template,
                {"template_id": key, "expected_revision": 1, "text": YEARLY, **vehicle},
            ),
            (
                rules.set_template_active,
                {"template_id": key, "expected_revision": 1, "active": False, **vehicle},
            ),
            (
                rules.apply_template,
                {
                    "template_id": key,
                    "expected_revision": 1,
                    "targets": [Target(str(self.medic1.pk), START)],
                },
            ),
            (rules.set_margins, {"expected_revision": 0, "margins": Margins(14), **vehicle}),
        )
        margins = rules.starting_margins(VEHICLE_MAINTENANCE)
        for command, values in commands:
            if command is rules.set_margins:
                values["margins"] = replace(margins, time_margin_days=14)
            for actor in (self.supervisor, self.crew):
                with self.subTest(command=command.__name__, actor=actor.display_name):
                    denied = AuditEvent.objects.filter(actor_user=actor, outcome="DENIED")
                    before = denied.count()
                    with self.assertRaises(CommandDenied):
                        self.do(command, actor=actor, **values)
                    self.assertEqual(denied.count(), before + 1)
            only = {EQUIPMENT_MAINTENANCE}
            with (
                self.subTest(command=command.__name__, module="off"),
                test_agency_modules(only),
                test_agency_modules(only, agency_id=str(self.org.pk)),
                self.assertRaises(CommandDenied),
            ):
                self.do(command, actor=self.admin, **values)
        # The Vehicle Officer starts without Equipment maintenance (MAZ-2).
        with self.assertRaises(CommandDenied):
            self.template(YEARLY, EQUIPMENT_MAINTENANCE)

    def test_another_agencys_rule_and_vehicle_are_not_found(self):
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = self.vehicle("Foreign", other)
        self.refused(
            "VEHICLE_NOT_FOUND",
            rules.create_rule,
            vehicle_id=str(foreign.pk),
            text=OIL,
            start=START,
        )
        self.refused(
            "RULE_NOT_FOUND",
            rules.end_rule,
            rule_id=str(uuid4()),
            expected_revision=1,
            reason="None",
        )

    def test_the_same_operation_is_recorded_once(self):
        context = self.context(self.officer)
        values = {"vehicle_id": str(self.medic1.pk), "text": OIL, "start": START}
        first = rules.create_rule(**values, **context)
        again = rules.create_rule(**values, **context)
        self.assertEqual((again.replayed, again.body), (True, first.body))
        self.assertEqual(MaintenanceRuleVersion.objects.count(), 1)
        audit = AuditEvent.objects.get(action=rules.RULE_CREATE, outcome="SUCCEEDED")
        self.assertEqual(audit.new_snapshot["values"]["rules"][0]["distance_amount"], "5000.0")

    def race(self, *commands):
        """Run the commands at the same time; returns each one's refusal code or None."""
        barrier, codes = threading.Barrier(len(commands)), [None] * len(commands)

        def run(place, command):
            try:
                barrier.wait(timeout=20)
                with (
                    test_agency_modules(self.modules),
                    test_agency_modules(self.modules, agency_id=str(self.org.pk)),
                ):
                    command()
            except RuleRefused as refusal:
                codes[place] = refusal.reason_code
            except Exception as error:
                codes[place] = repr(error)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=run, args=(place, command))
            for place, command in enumerate(commands)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        return codes

    def test_of_two_changes_made_at_once_one_wins(self):
        rule_id, key = self.rule(), self.template()

        def change(actor, name):
            return lambda: self.do(
                rules.change_rule,
                actor=actor,
                rule_id=rule_id,
                expected_revision=1,
                text=replace(OIL, name=name),
                start=START,
            )

        def retitle(actor, name):
            return lambda: self.do(
                rules.change_template,
                actor=actor,
                module=VEHICLE_MAINTENANCE,
                template_id=key,
                expected_revision=1,
                text=replace(OIL, name=name),
            )

        for stale, build in (("STALE_RULE", change), ("STALE_TEMPLATE", retitle)):
            with self.subTest(stale=stale):
                codes = self.race(build(self.officer, "First"), build(self.admin, "Second"))
                self.assertCountEqual(codes, [None, stale])


class MarginTests(RuleCase):
    def test_margins_are_set_by_module_and_a_stale_page_is_refused(self):
        """MRL-8."""
        organization_id = str(self.org.pk)
        self.assertEqual(
            rules.current_margins(organization_id, VEHICLE_MAINTENANCE),
            (0, Margins(30, Decimal("500"), Decimal("800"), Decimal("25"))),
        )
        wanted = Margins(14, Decimal("250"), Decimal("400"), Decimal("10"))
        values = {"module": VEHICLE_MAINTENANCE, "expected_revision": 0}
        self.do(rules.set_margins, margins=wanted, **values)
        self.assertEqual(rules.current_margins(organization_id, VEHICLE_MAINTENANCE), (1, wanted))
        self.assertEqual(
            rules.current_margins(organization_id, EQUIPMENT_MAINTENANCE), (0, Margins(30))
        )
        self.refused("STALE_MARGINS", rules.set_margins, margins=wanted, **values)
        self.refused(
            "NO_CHANGE",
            rules.set_margins,
            module=VEHICLE_MAINTENANCE,
            expected_revision=1,
            margins=wanted,
        )
        self.refused(
            "INVALID_RULE", rules.set_margins, margins=Margins(14, Decimal("-1")), **values
        )
        self.refused(
            "TIME_ONLY",
            rules.set_margins,
            module=EQUIPMENT_MAINTENANCE,
            expected_revision=0,
            margins=wanted,
            actor=self.admin,
        )


class DueListTests(RuleCase):
    AT = datetime(2026, 7, 20, 12, tzinfo=UTC)

    def states(self, at=None):
        return {
            (item.vehicle.display_name, item.version.name): item.state
            for item in due_items(self.org, at=at or self.AT)
        }

    def test_the_most_urgent_part_decides_and_the_list_is_in_that_order(self):
        """MNT-2, MDUE-2, AC-59(1)."""
        self.reading(self.medic1, 46100, engine_hours=900)
        start = Start(date(2026, 1, 31), odometer=Decimal("41000"))
        self.rule(start=start)
        self.rule(YEARLY)
        self.rule(replace(OIL, name="No reading known"), START)
        self.rule(replace(YEARLY, name="Six months", time_amount=6, time_unit="months"))
        items = due_items(self.org, at=self.AT)
        self.assertEqual(
            [(item.version.name, item.state) for item in items],
            [
                ("Oil and filter", "overdue"),
                ("No reading known", "due_soon"),
                ("Six months", "due_soon"),
                ("Annual service", "not_due"),
            ],
        )
        usage = next(part for part in items[0].result.parts if part.kind == "usage")
        self.assertEqual(
            (usage.due_value, usage.current_value), (Decimal("46000"), Decimal("46100"))
        )
        unknown = next(part for part in items[1].result.parts if part.kind == "usage")
        self.assertEqual(unknown.unknown_reason, "starting_reading_missing")

    def test_dates_are_the_agencys(self):
        """MDUE-3: due 31 July in the agency's zone; overdue when that day ends there."""
        Organization.objects.filter(pk=self.org.pk).update(station_zone="America/New_York")
        self.org.refresh_from_db()
        self.rule(replace(YEARLY, time_amount=6, time_unit="months"))
        name = ("Medic 1", "Annual service")
        still, past = datetime(2026, 8, 1, 3, 59, tzinfo=UTC), datetime(2026, 8, 1, 4, tzinfo=UTC)
        self.assertEqual(self.states(still)[name], "due_soon")
        self.assertEqual(self.states(past)[name], "overdue")

    def test_a_first_reading_in_the_other_unit_makes_the_distance_unknown(self):
        """MRL-3, MDUE-4, and a change of the rule ends it."""
        rule_id = self.rule(start=Start(START.on, odometer=Decimal("41000")))
        self.reading(self.medic1, 70000, unit="km")
        item = due_items(self.org, at=datetime(2026, 3, 1, tzinfo=UTC))[0]
        self.assertEqual(item.state, "unknown")
        reasons = {part.unknown_reason for part in item.result.parts if part.kind == "usage"}
        self.assertEqual(reasons, {"unit_mismatch"})
        change = {"rule_id": rule_id, "expected_revision": 1}
        self.refused(
            "VEHICLE_UNIT",
            rules.change_rule,
            text=replace(OIL, name="Oil"),
            start=START,
            **change,
        )
        self.do(
            rules.change_rule,
            text=replace(OIL, distance_amount=Decimal("8000"), distance_unit="km"),
            start=Start(START.on, odometer=Decimal("66000")),
            **change,
        )
        item = due_items(self.org, at=datetime(2026, 3, 1, tzinfo=UTC))[0]
        self.assertEqual(item.state, "not_due")

    def test_the_agencys_margins_are_used(self):
        self.rule(YEARLY)
        at = datetime(2026, 12, 20, tzinfo=UTC)
        self.assertEqual(self.states(at), {("Medic 1", "Annual service"): "not_due"})
        self.do(
            rules.set_margins,
            module=VEHICLE_MAINTENANCE,
            expected_revision=0,
            margins=replace(rules.starting_margins(VEHICLE_MAINTENANCE), time_margin_days=60),
        )
        self.assertEqual(self.states(at), {("Medic 1", "Annual service"): "due_soon"})

    def test_ended_rules_and_inactive_vehicles_are_not_listed(self):
        """MDUE-6: they are computed as before when the vehicle is active again."""
        ended = self.rule(YEARLY)
        self.rule(YEARLY, vehicle=self.medic2)
        self.do(rules.end_rule, rule_id=ended, expected_revision=1, reason="Not needed")
        Vehicle.objects.filter(pk=self.medic2.pk).update(active=False)
        self.assertEqual(self.states(), {})
        self.assertEqual(
            [item.state for item in vehicle_items(self.org, str(self.medic1.pk), at=self.AT)],
            ["ended"],
        )
        Vehicle.objects.filter(pk=self.medic2.pk).update(active=True)
        self.assertEqual(self.states(), {("Medic 2", "Annual service"): "not_due"})

    def test_another_agencys_rules_are_not_listed(self):
        self.rule(YEARLY)
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.assertEqual(due_items(other, at=self.AT), [])
        self.assertEqual(vehicle_items(other, str(self.medic1.pk), at=self.AT), [])

    def test_a_larger_fleet_takes_no_more_queries(self):
        def queries():
            with CaptureQueriesContext(connection) as captured:
                count = len(due_items(self.org, at=self.AT))
            return count, len(captured)

        for vehicle in (self.medic1, self.medic2):
            self.reading(vehicle, 1000, engine_hours=10)
            self.rule(vehicle=vehicle)
        small = queries()
        for number in range(3, 23):
            vehicle = self.vehicle(f"Medic {number}")
            self.reading(vehicle, 1000 + number)
            self.rule(vehicle=vehicle)
            self.rule(YEARLY, vehicle=vehicle)
        large = queries()
        self.assertEqual((small[0], large[0]), (2, 42))
        self.assertEqual(small[1], large[1])

    def test_the_newest_effective_reading_is_the_one_a_check_would_compare_with(self):
        from cya.odometer.models import OdometerEntry
        from cya.odometer.readings import latest_readings, previous_reading

        for value in (1000, 1200, 1100):
            self.reading(self.medic1, value, confirm_anomaly=True)
        self.reading(self.medic2, 500)
        ids = [str(self.medic1.pk), str(self.medic2.pk)]
        found = latest_readings(OdometerEntry, str(self.org.pk), ids)
        self.assertEqual(
            {vehicle_id: row.pk for vehicle_id, row in found.items()},
            {v: previous_reading(OdometerEntry, str(self.org.pk), v).pk for v in ids},
        )
        self.assertEqual(found[ids[0]].value, Decimal("1100"))

    def test_the_limits_of_a_reading_are_those_of_ambulance_checks(self):
        from cya.maintenance import models
        from cya.odometer import models as odometer

        self.assertEqual(
            (models.READING_DIGITS, models.READING_LIMIT),
            (odometer.READING_DIGITS, odometer.READING_LIMIT),
        )

    def test_the_database_refuses_a_vehicle_of_another_agency(self):
        """The key is in cya_module_links, as neither module's tables need the other's."""
        rule = MaintenanceRule.objects.get(pk=self.rule())
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        rule.pk, rule.vehicle_id = str(uuid4()), str(self.vehicle("Foreign", other).pk)
        with self.assertRaisesRegex(DatabaseError, "foreign key"), transaction.atomic():
            rule.save(force_insert=True)
