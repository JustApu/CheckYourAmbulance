"""The database keeps an asset's records and a vehicle's apart (SPEC 19.0.0 MRL-1, MWK-1, #812).

These tests write rows directly: the rules hold for a write no command checked.
"""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.db import DatabaseError, transaction

from cya.maintenance import assets, rules, work
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.models import (
    MaintenanceCompletion,
    MaintenanceProblemLink,
    MaintenanceRule,
    MaintenanceRuleVersion,
    MaintenanceTemplate,
    MaintenanceWork,
    MaintenanceWorkDraft,
    MaintenanceWorkVersion,
)
from cya.maintenance.tests.test_readings import day
from cya.maintenance.tests.test_rules import YEARLY
from cya.maintenance.tests.test_work import WorkCase
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.agency_case import ids, other_agency


class AssetSubjectTests(WorkCase):
    def setUp(self):
        super().setUp()
        self.asset = self.new_asset("SYN-1")
        self.other_asset = self.new_asset("SYN-2")

    def new_asset(self, tag):
        return assets.create_equipment_asset(
            values={"asset_tag": tag, "name": f"Synthetic monitor {tag}"}, **self.context()
        ).body["asset_id"]

    def by(self, command_type):
        receipt = self.receipt(command_type)
        return {
            "organization": self.org,
            "command": receipt,
            "actor_user": self.officer,
            "recorded_at": receipt.recorded_at,
        }

    def roles(self):
        return {"actor_roles_at_time": [], "actor_custom_roles_at_time": []}

    def asset_rule(self, asset=None, **version):
        """An asset's rule and its first version, as the commands of issue #812 will write them."""
        by = self.by(rules.RULE_CREATE)
        rule = MaintenanceRule.objects.create(asset_id=asset or self.asset, **by)
        MaintenanceRuleVersion.objects.create(
            rule=rule,
            revision=1,
            event="CREATED",
            active=True,
            **{
                "name": "Battery test",
                "instructions": "",
                "time_amount": 1,
                "time_unit": "years",
                "start_on": date(2026, 1, 1),
                **version,
            },
            **by,
            **self.roles(),
        )
        return rule

    def asset_work(self, asset=None):
        by = self.by(work.WORK_POST)
        posted = MaintenanceWork.objects.create(asset_id=asset or self.asset, **by)
        return MaintenanceWorkVersion.objects.create(
            work=posted,
            revision=1,
            event="POSTED",
            kind="PREVENTIVE",
            performed_at=day(1, 10),
            description="Battery replaced",
            performed_by="Station 1",
            **by,
            **self.roles(),
        )

    def draft(self, **values):
        by = self.by(work.DRAFT_SAVE)
        return MaintenanceWorkDraft.objects.create(
            kind="REPAIR",
            created_by=self.officer,
            created_at=by["recorded_at"],
            **by,
            **values,
        )

    def impossible(self, message, call):
        with self.assertRaisesMessage(DatabaseError, message), transaction.atomic():
            call()

    def test_a_record_has_one_subject_that_exists(self):
        vehicle = str(self.medic1.pk)
        for name, create in (
            (
                "maint_rule",
                lambda **ids: MaintenanceRule.objects.create(**ids, **self.by(rules.RULE_CREATE)),
            ),
            (
                "maint_work",
                lambda **ids: MaintenanceWork.objects.create(**ids, **self.by(work.WORK_POST)),
            ),
            ("maint_work_d", self.draft),
        ):
            with self.subTest(name=name):
                self.impossible(f"{name}_subject", create)
                self.impossible(
                    f"{name}_subject", lambda c=create: c(vehicle_id=vehicle, asset_id=self.asset)
                )
                self.impossible(f"{name}_asset_org_fk", lambda c=create: c(asset_id=str(uuid4())))
                self.impossible(f"cya_{name}_asset_id_uuid", lambda c=create: c(asset_id="x"))
                self.assertIsNone(create(asset_id=self.asset).vehicle_id)
                self.assertIsNone(create(vehicle_id=vehicle).asset_id)

    def test_a_record_names_an_asset_of_its_own_agency(self):
        other, other_admin = other_agency()
        modules = {EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE}
        with test_agency_modules(modules, agency_id=str(other.pk)):
            bootstrap_maintenance_access(str(other.pk), EQUIPMENT_MAINTENANCE)
            foreign = assets.create_equipment_asset(
                values={"asset_tag": "SYN-1", "name": "Synthetic other monitor"},
                organization_id=str(other.pk),
                actor_id=str(other_admin.pk),
                **ids(),
            ).body["asset_id"]
        by = self.by
        for name, create in (
            (
                "maint_rule",
                lambda: MaintenanceRule.objects.create(asset_id=foreign, **by(rules.RULE_CREATE)),
            ),
            (
                "maint_work",
                lambda: MaintenanceWork.objects.create(asset_id=foreign, **by(work.WORK_POST)),
            ),
            ("maint_work_d", lambda: self.draft(asset_id=foreign)),
        ):
            with self.subTest(name=name):
                self.impossible(f"{name}_asset_org_fk", create)

    def test_an_asset_rule_counts_time_only(self):
        self.asset_rule()
        for change in (
            {"distance_amount": Decimal(5000), "distance_unit": "MI"},
            {"hours_amount": Decimal(100)},
            {"start_hours": Decimal(10)},
            {
                "distance_amount": Decimal(5000),
                "distance_unit": "MI",
                "start_odometer": Decimal(10),
            },
        ):
            with self.subTest(change=change):
                self.impossible(
                    "an asset rule counts time only", lambda c=change: self.asset_rule(**c)
                )

    def test_a_rule_names_a_template_of_its_own_module(self):
        templates = {}
        for module in (VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE):
            template_id = self.do(
                rules.create_template, actor=self.admin, module=module, text=YEARLY
            )["template_id"]
            templates[module] = MaintenanceTemplate.objects.get(template_key=template_id)
        self.asset_rule(source_template=templates[EQUIPMENT_MAINTENANCE])
        self.impossible(
            "a rule needs a template of its own module",
            lambda: self.asset_rule(source_template=templates[VEHICLE_MAINTENANCE]),
        )
        version = MaintenanceRuleVersion.objects.get(rule_id=self.oil)
        fields = {f.attname: getattr(version, f.attname) for f in version._meta.concrete_fields}
        by = self.by(rules.RULE_CHANGE)
        fields.update(
            id=str(uuid4()),
            revision=2,
            event="CHANGED",
            command_id=by["command"].pk,
            recorded_at=by["recorded_at"],
        )
        self.impossible(
            "a rule needs a template of its own module",
            lambda: MaintenanceRuleVersion.objects.create(
                **{**fields, "source_template_id": templates[EQUIPMENT_MAINTENANCE].pk}
            ),
        )
        MaintenanceRuleVersion.objects.create(
            **{**fields, "source_template_id": templates[VEHICLE_MAINTENANCE].pk}
        )

    def test_work_completes_rules_of_its_own_asset(self):
        own, other = self.asset_rule(), self.asset_rule(self.other_asset)
        version = self.asset_work()

        def complete(rule_id, of=version):
            return MaintenanceCompletion.objects.create(
                organization=self.org, version=of, rule_id=str(rule_id)
            )

        complete(own.pk)
        for rule_id in (other.pk, self.oil):
            with self.subTest(rule_id=rule_id):
                self.impossible(
                    "work completes rules of its own vehicle or asset",
                    lambda r=rule_id: complete(r),
                )
        self.post(self.text(rule_ids=()))
        vehicle_work = MaintenanceWorkVersion.objects.get(work__vehicle_id=str(self.medic1.pk))
        self.impossible(
            "work completes rules of its own vehicle or asset",
            lambda: complete(own.pk, vehicle_work),
        )

    def test_a_draft_keeps_its_subject(self):
        """A comparison with NULL is never true, so a plain <> would let the subject change."""
        vehicle, other = str(self.medic1.pk), str(self.medic2.pk)
        for start, change in (
            ({"asset_id": self.asset}, {"asset_id": self.other_asset}),
            ({"asset_id": self.asset}, {"asset_id": None, "vehicle_id": vehicle}),
            ({"vehicle_id": vehicle}, {"vehicle_id": other}),
            ({"vehicle_id": vehicle}, {"vehicle_id": None, "asset_id": self.asset}),
        ):
            with self.subTest(start=start, change=change):
                draft = self.draft(**start)
                by = self.by(work.DRAFT_SAVE)
                rows = MaintenanceWorkDraft.objects.filter(pk=draft.pk)
                saved = {
                    "revision": 2,
                    "command": by["command"],
                    "recorded_at": by["recorded_at"],
                }
                self.impossible(
                    "a maintenance draft cannot change that way",
                    lambda r=rows, s=saved, c=change: r.update(**s, **c),
                )
                rows.update(**saved, description="Still the same subject")

    def test_asset_work_has_no_readings_and_no_vehicle_problems(self):
        self.impossible(
            "maint_work_d_asset_time",
            lambda: self.draft(asset_id=self.asset, hours=Decimal(5)),
        )
        reading = self.record(100, vehicle=self.medic2)["odometer"]
        version = self.asset_work()
        fields = {f.attname: getattr(version, f.attname) for f in version._meta.concrete_fields}
        by = self.by(work.WORK_CORRECT)
        self.impossible(
            "work names a reading of its own vehicle",
            lambda: MaintenanceWorkVersion.objects.create(
                **{
                    **fields,
                    "id": str(uuid4()),
                    "revision": 2,
                    "event": "CORRECTED",
                    "reason": "x",
                    "command_id": by["command"].pk,
                    "recorded_at": by["recorded_at"],
                    "odometer_reading_id": reading,
                }
            ),
        )
        by = self.by("MAINTENANCE_WORK_PROBLEM_LINK")
        self.impossible(
            "work links to problems of its own vehicle",
            lambda: MaintenanceProblemLink.objects.create(
                work_id=version.work_id,
                problem_id=str(uuid4()),
                revision=1,
                event="LINKED",
                **by,
                **self.roles(),
            ),
        )
