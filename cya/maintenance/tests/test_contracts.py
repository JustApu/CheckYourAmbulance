"""Contracts: what each person may see and change (SPEC 19.0.0 §11.8, AC-62; issue #813)."""

import json
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cya.authorization.custom_roles import assign_custom_role
from cya.authorization.inventory_bootstrap import bootstrap_supplier_access
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent, CommandReceipt
from cya.maintenance import assets, contracts
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.maintenance.contracts import (
    ContractText,
    CoverChange,
    TermChange,
    contract_history,
    contract_list,
    contract_view,
    contracts_in_force,
)
from cya.maintenance.models import MaintenanceContract, MaintenanceContractTerm
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.maintenance.tests.test_rules import RuleCase
from cya.maintenance.tests.test_work_races import RaceCase
from cya.maintenance.vendors import service_vendors
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.testing.agency_case import ids, other_agency
from cya.testing.installed import requires_full_install
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

YEAR = TermChange(date(2026, 1, 1), date(2026, 12, 31))
SECRET = "Synthetic hidden words"


def everything(view):
    """Every word a page could print of this view."""
    return json.dumps(asdict(view), default=str)


@requires_full_install
@override_settings(**real_collaborator_settings())
class ContractCase(RaceCase):
    """One person for each combination of groups that MCO-6 tells apart."""

    def setUp(self):
        super().setUp()
        self.vendor_id, self.role_of = self.make_vendor(), {}
        self.asset = self.do(
            assets.create_equipment_asset,
            actor=self.admin,
            values={"asset_tag": "SYN-1", "name": "Synthetic monitor"},
        )["asset_id"]
        all_groups = ("view", "contracts", "costs")
        self.vehicles_only = self.person("vehicles", {VEHICLE_MAINTENANCE: all_groups})
        self.assets_only = self.person("assets", {EQUIPMENT_MAINTENANCE: all_groups})
        both = {VEHICLE_MAINTENANCE: all_groups, EQUIPMENT_MAINTENANCE: all_groups}
        self.both = self.person("both", both)
        self.no_costs = self.person("nocosts", {module: all_groups[:2] for module in both})
        self.viewer = self.person("viewer", {module: ("view",) for module in both})

    def do(self, command, **values):
        """A second after the last one: what one instant recorded counts as one command."""
        self.at(timezone.now() + timedelta(seconds=1))
        return super().do(command, **values)

    def make_vendor(self, name="Synthetic Garage"):
        """Added on the supplier page, as people do: the directory belongs to Inventory too."""
        bootstrap_supplier_access(str(self.org.pk))
        boss = RoleHttpHarness(organization=self.org).sign_in("admin")[0]
        boss.get("/inventory/suppliers/")
        boss.post(
            "/inventory/suppliers/",
            {
                "csrfmiddlewaretoken": boss.cookies["csrftoken"].value,
                "operation_id": str(uuid4()),
                "name": name,
                "service_vendor_shown": "1",
                "service_vendor": "1",
            },
        )
        return next(row["id"] for row in service_vendors(str(self.org.pk)) if row["name"] == name)

    def person(self, name, groups):
        user, role = self.make_user(name), self.custom_role(f"Synthetic {name}")
        self.role_of[name] = role
        assign_custom_role(
            custom_role_id=role, user_id=str(user.pk), assigned=True, **self.context()
        )
        for module, held in groups.items():
            self.set_groups(module, role, *held)
        return user

    def create(self, *, actor=None, scope=VEHICLE_SCOPE, terms=(YEAR,), cover=None, **text):
        if cover is None:
            subject = {"vehicle": str(self.medic1.pk), "asset": self.asset}[scope.kind]
            cover = (CoverChange(scope.kind, (subject,), text=f"{scope.kind} words"),)
        text = {"kind": "SERVICE", "name": "Synthetic plan", "vendor_id": self.vendor_id, **text}
        return self.do(
            contracts.create_contract,
            actor=actor or self.both,
            scope=scope,
            text=ContractText(**text),
            terms=terms,
            cover=cover,
        )["contract_id"]

    def share(self, contract_id, *, text="asset words"):
        self.cover(contract_id, CoverChange("asset", (self.asset,), text=text))

    def cover(self, contract_id, *changes, actor=None, scope=VEHICLE_SCOPE):
        return self.do(
            contracts.save_cover,
            actor=actor or self.both,
            scope=scope,
            contract_id=contract_id,
            cover=changes,
        )

    def terms(self, contract_id, *changes, actor=None, scope=VEHICLE_SCOPE):
        return self.do(
            contracts.save_terms,
            actor=actor or self.both,
            scope=scope,
            contract_id=contract_id,
            terms=changes,
        )

    def end(self, contract_id, reason=SECRET, *, actor=None, revision=1, scope=VEHICLE_SCOPE):
        return self.do(
            contracts.end_contract,
            actor=actor or self.both,
            scope=scope,
            contract_id=contract_id,
            expected_revision=revision,
            reason=reason,
        )

    def denied(self, command, *, actor, **values):
        with self.assertRaises(CommandDenied):
            self.do(command, actor=actor, **values)


class VisibilityTests(ContractCase):
    def test_a_shared_contract_shows_each_module_its_own_part(self):
        """AC-62(1), both ways round."""
        # Its name has no word that the rest of the contract has too.
        medic = RuleCase.vehicle(self, "Medic 9")
        cover = CoverChange("vehicle", (str(medic.pk),), text="vehicle words")
        contract_id = self.create(cover=(cover,))
        self.share(contract_id)
        cases = (
            (self.vehicles_only, VEHICLE_SCOPE, "Medic 9", "vehicle words"),
            (self.assets_only, ASSET_SCOPE, "SYN-1 — Synthetic monitor", "asset words"),
        )
        hidden = {
            "vehicle": (self.asset, "SYN-1 — Synthetic monitor", "asset words"),
            "asset": (str(medic.pk), "Medic 9", "vehicle words"),
        }
        for user, scope, name, words in cases:
            with self.subTest(scope.kind):
                view = contract_view(user, scope, contract_id)
                self.assertEqual(set(view.sections), {scope.kind})
                self.assertEqual(view.sections[scope.kind].subjects[0].name, name)
                self.assertEqual(view.sections[scope.kind].coverage, words)
                self.assertTrue(view.withheld)
                text = everything(view) + str(contract_history(user, scope, contract_id))
                for secret in hidden[scope.kind]:
                    self.assertNotIn(secret, text)
                other = ASSET_SCOPE if scope is VEHICLE_SCOPE else VEHICLE_SCOPE
                self.assertIsNone(contract_view(user, other, contract_id))
                self.assertEqual(contract_list(user, other), ())
                self.assertEqual(contract_history(user, other, contract_id), ())
                for secret in hidden[scope.kind][1:]:
                    self.assertEqual(contract_list(user, scope, search=secret), ())
        for scope in (VEHICLE_SCOPE, ASSET_SCOPE):
            view = contract_view(self.both, scope, contract_id)
            self.assertEqual(set(view.sections), {"vehicle", "asset"})
            self.assertFalse(view.withheld)
            self.assertIsNone(contract_view(self.viewer, scope, contract_id))

    def test_taking_out_the_last_own_subject_tells_no_more_than_the_page_does(self):
        """MCO-6: that others are covered is told; what they are, or how many, is not."""
        shared, once_shared = self.create(), self.create()
        for contract_id in (shared, once_shared):
            self.share(contract_id)
        self.cover(once_shared, CoverChange("asset", remove=(self.asset,)))
        last = CoverChange("vehicle", remove=(str(self.medic1.pk),))
        self.refused(
            "NO_SUBJECT",
            contracts.save_cover,
            actor=self.vehicles_only,
            scope=VEHICLE_SCOPE,
            contract_id=once_shared,
            cover=(last,),
        )
        answer = self.cover(shared, last, actor=self.vehicles_only)
        self.assertNotIn(self.asset, str(answer))
        self.assertIsNone(contract_view(self.vehicles_only, VEHICLE_SCOPE, shared))
        self.assertEqual(
            contract_view(self.assets_only, ASSET_SCOPE, shared).sections["asset"].subjects[0].id,
            self.asset,
        )

    def test_the_limit_on_subjects_does_not_count_the_withheld_ones(self):
        contract_id = self.create()
        self.share(contract_id)
        medic3 = str(RuleCase.vehicle(self, "Medic 3").pk)
        with patch.object(contracts, "MAX_SUBJECTS", 2):
            # Two vehicles and an asset are more than two together.
            self.cover(
                contract_id,
                CoverChange("vehicle", (str(self.medic2.pk),)),
                actor=self.vehicles_only,
            )
            self.refused(
                "TOO_MANY_SUBJECTS",
                contracts.save_cover,
                actor=self.vehicles_only,
                scope=VEHICLE_SCOPE,
                contract_id=contract_id,
                cover=(CoverChange("vehicle", (medic3,)),),
            )

    def test_a_contract_of_one_module_is_not_marked_as_covering_others(self):
        contract_id = self.create()
        self.assertFalse(contract_view(self.vehicles_only, VEHICLE_SCOPE, contract_id).withheld)
        self.assertIsNone(contract_view(self.both, ASSET_SCOPE, contract_id))

    def test_a_cost_of_a_shared_contract_needs_costs_in_both_modules(self):
        """MCO-6: an entered cost and no cost look the same to someone who may not see it."""
        paid = self.create(terms=(TermChange(YEAR.start_on, YEAR.end_on, cost=Decimal("1200.50")),))
        unknown = self.create()
        self.assertEqual(
            contract_view(self.vehicles_only, VEHICLE_SCOPE, paid).terms[0].cost,
            Decimal("1200.50"),
        )
        for contract_id in (paid, unknown):
            self.share(contract_id)
        hidden = {
            user: [contract_view(user, scope, one).terms for one in (paid, unknown)]
            for user, scope in (
                (self.vehicles_only, VEHICLE_SCOPE),
                (self.assets_only, ASSET_SCOPE),
                (self.no_costs, VEHICLE_SCOPE),
            )
        }
        for with_cost, without in hidden.values():
            self.assertEqual(with_cost, without)
            self.assertFalse(with_cost[0].cost_shown)
        seen = contract_view(self.both, ASSET_SCOPE, paid).terms[0]
        self.assertEqual((seen.cost, seen.cost_shown), (Decimal("1200.50"), True))
        for user in (self.vehicles_only, self.no_costs):
            shown = str(contract_history(user, VEHICLE_SCOPE, paid))
            self.assertNotIn("1200.5", shown)
            self.assertNotIn("Cost", shown)
        self.assertIn("1200.5", str(contract_history(self.both, VEHICLE_SCOPE, paid)))

    def test_what_was_shared_stays_withheld_after_the_other_module_is_removed(self):
        """MCO-6, before, during and after."""
        contract_id = self.create(
            terms=(TermChange(YEAR.start_on, YEAR.end_on, cost=Decimal("10")),)
        )
        self.share(contract_id)
        self.terms(
            contract_id,
            TermChange(
                YEAR.start_on,
                YEAR.end_on,
                number=1,
                revision=1,
                cost=Decimal("777"),
                cost_revision=1,
            ),
        )
        self.cover(contract_id, CoverChange("asset", remove=(self.asset,)))
        view = contract_view(self.vehicles_only, VEHICLE_SCOPE, contract_id)
        self.assertTrue(view.withheld)
        self.assertIsNone(view.terms[0].cost)
        history = str(contract_history(self.vehicles_only, VEHICLE_SCOPE, contract_id))
        self.assertNotIn("777", history)
        self.assertNotIn("Synthetic monitor", history)
        # A cost entered after the sharing is one module's own again.
        self.terms(
            contract_id,
            TermChange(
                YEAR.start_on,
                YEAR.end_on,
                number=1,
                revision=1,
                cost=Decimal("888"),
                cost_revision=2,
            ),
        )
        view = contract_view(self.vehicles_only, VEHICLE_SCOPE, contract_id)
        self.assertEqual(view.terms[0].cost, Decimal("888"))
        history = str(contract_history(self.vehicles_only, VEHICLE_SCOPE, contract_id))
        self.assertNotIn("777", history)
        self.assertIsNone(contract_view(self.both, ASSET_SCOPE, contract_id))

    def test_the_reason_a_shared_contract_ended_needs_both_modules(self):
        contract_id = self.create()
        self.share(contract_id)
        self.end(contract_id)
        view = contract_view(self.vehicles_only, VEHICLE_SCOPE, contract_id)
        self.assertEqual((view.state.name, view.reason, view.withheld), ("ended", None, True))
        self.assertNotIn(
            SECRET, str(contract_history(self.vehicles_only, VEHICLE_SCOPE, contract_id))
        )
        self.assertEqual(contract_view(self.both, ASSET_SCOPE, contract_id).reason, SECRET)

    def test_a_module_that_the_agency_lacks_is_withheld_from_everyone(self):
        """AC-62(1): the same when the agency does not have the other module."""
        contract_id = self.create(
            terms=(TermChange(YEAR.start_on, YEAR.end_on, cost=Decimal("10")),)
        )
        self.share(contract_id)
        only = {VEHICLE_CHECKS, VEHICLE_MAINTENANCE}
        with test_agency_modules(only, agency_id=str(self.org.pk)), test_agency_modules(only):
            view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
            self.assertEqual(set(view.sections), {"vehicle"})
            self.assertTrue(view.withheld)
            self.assertFalse(view.terms[0].cost_shown)
            self.assertNotIn("costs", view.can)
            self.assertIn("terms", view.can)
            self.assertNotIn("asset words", everything(view))
        self.assertFalse(contract_view(self.both, VEHICLE_SCOPE, contract_id).withheld)

    def test_the_audit_trail_does_not_repeat_what_is_withheld(self):
        contract_id = self.create(
            terms=(TermChange(YEAR.start_on, YEAR.end_on, cost=Decimal("4321.09")),),
            cover=(CoverChange("vehicle", (str(self.medic1.pk),), text=SECRET),),
        )
        self.share(contract_id, text=SECRET)
        self.end(contract_id)
        rows = AuditEvent.objects.filter(organization=self.org).values_list(
            "prior_snapshot", "new_snapshot"
        )
        self.assertNotIn(SECRET, str(list(rows)))
        self.assertNotIn("4321", str(list(rows)))
        self.assertIn("costs_recorded", str(list(rows)))


class ChangeTests(ContractCase):
    def test_a_contract_is_created_with_its_terms_and_cover(self):
        """MCO-1, MCO-2."""
        contract_id = self.create(
            kind="WARRANTY", number="W-1", terms=(YEAR, TermChange(date(2027, 1, 1)))
        )
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual(
            (view.kind, view.name, view.number, view.vendor_name, view.revision),
            ("WARRANTY", "Synthetic plan", "W-1", "Synthetic Garage", 1),
        )
        self.assertEqual([term.end_on for term in view.terms], [date(2026, 12, 31), None])
        self.assertEqual(view.state.name, "active")

    def test_each_history_entry_has_the_name_and_kind_of_that_time(self):
        """MCO-4."""
        contract_id = self.create()
        self.share(contract_id)
        self.do(
            contracts.change_contract,
            actor=self.both,
            scope=VEHICLE_SCOPE,
            contract_id=contract_id,
            expected_revision=1,
            text=ContractText("WARRANTY", "Renamed plan", self.vendor_id),
        )
        self.terms(contract_id, TermChange(date(2027, 1, 1)))
        for user in (self.both, self.vehicles_only):
            history = contract_history(user, VEHICLE_SCOPE, contract_id)
            self.assertEqual(len({entry.at for entry in history}), 4 if user == self.both else 3)
            for entry in history:
                then = contract_view(user, VEHICLE_SCOPE, contract_id, at=entry.at)
                self.assertEqual((entry.name, entry.kind), (then.name, then.kind))
            self.assertEqual(
                {(entry.name, entry.kind) for entry in history},
                {("Synthetic plan", "SERVICE"), ("Renamed plan", "WARRANTY")},
            )

    def test_a_renewal_keeps_the_earlier_term_and_says_nothing_about_its_cost(self):
        """AC-62(2)."""
        contract_id = self.create(
            terms=(TermChange(YEAR.start_on, YEAR.end_on, cost=Decimal("10")),)
        )
        self.share(contract_id)
        self.terms(
            contract_id,
            TermChange(date(2027, 1, 1), date(2027, 12, 31)),
            actor=self.no_costs,
        )
        self.denied(
            contracts.save_terms,
            actor=self.no_costs,
            scope=VEHICLE_SCOPE,
            contract_id=contract_id,
            terms=(TermChange(date(2028, 1, 1), cost=None),),
        )
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual([term.cost for term in view.terms], [Decimal("10"), None])
        self.assertTrue(view.terms[1].cost_shown)

    def test_nobody_changes_what_they_cannot_see(self):
        contract_id = self.create()
        self.share(contract_id)
        known = {"scope": VEHICLE_SCOPE, "contract_id": contract_id}
        text = ContractText("SERVICE", "Renamed", self.vendor_id)
        for user in (self.vehicles_only, self.viewer):
            self.denied(
                contracts.change_contract, actor=user, expected_revision=1, text=text, **known
            )
            self.denied(contracts.save_terms, actor=user, terms=(YEAR,), **known)
            self.denied(
                contracts.end_contract, actor=user, expected_revision=1, reason="no", **known
            )
            self.denied(
                contracts.save_cover,
                actor=user,
                cover=(CoverChange("asset", remove=(self.asset,)),),
                **known,
            )
        view = contract_view(self.vehicles_only, VEHICLE_SCOPE, contract_id)
        self.assertEqual(view.can, {"vehicle"})
        self.cover(
            contract_id,
            CoverChange("vehicle", (str(self.medic2.pk),)),
            actor=self.vehicles_only,
        )
        # The other module's page of the same contract is not theirs to use.
        self.denied(
            contracts.save_cover,
            actor=self.vehicles_only,
            scope=ASSET_SCOPE,
            contract_id=contract_id,
            cover=(CoverChange("vehicle", (str(self.medic1.pk),)),),
        )

    def test_the_last_subject_and_the_last_term_stay(self):
        contract_id = self.create()
        known = {"scope": VEHICLE_SCOPE, "contract_id": contract_id, "actor": self.both}
        self.refused(
            "NO_SUBJECT",
            contracts.save_cover,
            cover=(CoverChange("vehicle", remove=(str(self.medic1.pk),)),),
            **known,
        )
        gone = TermChange(YEAR.start_on, YEAR.end_on, number=1, revision=1, removed=True)
        self.refused("NO_TERM", contracts.save_terms, terms=(gone,), **known)
        self.terms(contract_id, gone, TermChange(date(2027, 1, 1)))
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual([term.number for term in view.terms], [2])

    def test_terms_may_not_overlap_and_a_change_names_what_its_page_showed(self):
        contract_id = self.create()
        known = {"scope": VEHICLE_SCOPE, "contract_id": contract_id, "actor": self.both}
        self.refused(
            "TERMS_OVERLAP",
            contracts.save_terms,
            terms=(TermChange(date(2026, 12, 31)),),
            **known,
        )
        longer = TermChange(YEAR.start_on, date(2027, 1, 31), number=1, revision=1)
        self.terms(contract_id, longer)
        self.refused("STALE_CONTRACT", contracts.save_terms, terms=(longer,), **known)
        self.refused(
            "STALE_CONTRACT",
            contracts.save_cover,
            cover=(CoverChange("vehicle", text="late", text_revision=0),),
            **known,
        )
        self.refused(
            "STALE_CONTRACT",
            contracts.save_cover,
            cover=(CoverChange("vehicle", (str(self.medic1.pk),)),),
            **known,
        )
        self.assertEqual(MaintenanceContractTerm.objects.count(), 2)

    def test_after_the_end_only_costs_may_be_added(self):
        """MCO-3: the day it ends is still in force."""
        contract_id = self.create()
        self.end(contract_id)
        known = {"scope": VEHICLE_SCOPE, "contract_id": contract_id, "actor": self.both}
        self.refused(
            "CONTRACT_ENDED", contracts.save_terms, terms=(TermChange(date(2028, 1, 1)),), **known
        )
        self.refused(
            "CONTRACT_ENDED", contracts.end_contract, expected_revision=2, reason="again", **known
        )
        self.refused(
            "CONTRACT_ENDED",
            contracts.save_cover,
            cover=(CoverChange("vehicle", (str(self.medic2.pk),)),),
            **known,
        )
        self.terms(
            contract_id,
            TermChange(YEAR.start_on, YEAR.end_on, number=1, revision=1, cost=Decimal("5")),
        )
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual((view.terms[0].cost, view.can), (Decimal("5"), {"costs"}))
        self.assertEqual(contract_list(self.both, VEHICLE_SCOPE), ())
        self.assertEqual(len(contract_list(self.both, VEHICLE_SCOPE, ended=True)), 1)
        found = contracts_in_force(self.both, VEHICLE_SCOPE, str(self.medic1.pk), view.ended_on)
        self.assertEqual([one.id for one in found], [contract_id])

    def test_a_repeated_request_writes_once(self):
        """REC-4."""
        context = self.context(self.both)
        values = {
            "scope": VEHICLE_SCOPE,
            "text": ContractText("SERVICE", "Synthetic plan", self.vendor_id),
            "terms": (YEAR,),
            "cover": (CoverChange("vehicle", (str(self.medic1.pk),)),),
        }
        first = contracts.create_contract(**values, **context).body
        again = {**context, "request_attempt_id": str(uuid4())}
        self.assertEqual(contracts.create_contract(**values, **again).body, first)
        self.assertEqual(MaintenanceContract.objects.count(), 1)

    def test_malformed_values_are_refused_before_anything_is_written(self):
        base = {"scope": VEHICLE_SCOPE, "actor": self.both}
        good = ContractText("SERVICE", "Synthetic plan", self.vendor_id)
        cover = (CoverChange("vehicle", (str(self.medic1.pk),)),)
        cases = (
            ("INVALID_CONTRACT", {"text": ContractText("LEASE", "x", self.vendor_id)}),
            ("INVALID_CONTRACT", {"text": ContractText("SERVICE", " ", self.vendor_id)}),
            ("INVALID_CONTRACT", {"text": ContractText("SERVICE", "x", "not-an-id")}),
            ("VENDOR_NOT_FOUND", {"text": ContractText("SERVICE", "x", str(uuid4()))}),
            ("INVALID_CONTRACT", {"terms": ()}),
            ("TERM_ENDS_FIRST", {"terms": (TermChange(date(2026, 2, 1), date(2026, 1, 1)),)}),
            ("INVALID_COST", {"terms": (TermChange(date(2026, 2, 1), cost=Decimal("-1")),)}),
            ("INVALID_COST", {"terms": (TermChange(date(2026, 2, 1), cost=Decimal("NaN")),)}),
            ("NO_SUBJECT", {"cover": (CoverChange("asset", (self.asset,)),)}),
            ("VEHICLE_NOT_FOUND", {"cover": (CoverChange("vehicle", (str(uuid4()),)),)}),
            ("INVALID_CONTRACT", {"cover": (CoverChange("vehicle", ("not-an-id",)),)}),
        )
        for code, changed in cases:
            with self.subTest(code=code, changed=changed):
                values = {"text": good, "terms": (YEAR,), "cover": cover, **changed}
                self.refused(code, contracts.create_contract, **base, **values)
        self.assertFalse(MaintenanceContract.objects.exists())
        contract_id = self.create()
        for change in (
            CoverChange("vehicle", ("not-an-id",)),
            CoverChange("vehicle", remove=("not-an-id",)),
        ):
            with self.subTest(change=change):
                self.refused(
                    "INVALID_CONTRACT",
                    contracts.save_cover,
                    contract_id=contract_id,
                    cover=(change,),
                    **base,
                )

    def test_another_agencys_contract_is_not_found(self):
        contract_id = self.create()
        other, stranger = other_agency()
        modules = {VEHICLE_CHECKS, VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE}
        with test_agency_modules(modules, agency_id=str(other.pk)):
            bootstrap_maintenance_access(str(other.pk), VEHICLE_MAINTENANCE)
            self.assertIsNone(contract_view(stranger, VEHICLE_SCOPE, contract_id))
            before = CommandReceipt.objects.count()
            with self.assertRaises(contracts.ContractRefused) as caught:
                contracts.end_contract(
                    scope=VEHICLE_SCOPE,
                    contract_id=contract_id,
                    expected_revision=1,
                    reason="no",
                    organization_id=str(other.pk),
                    actor_id=str(stranger.pk),
                    **ids(),
                )
        self.assertEqual(caught.exception.reason_code, "CONTRACT_NOT_FOUND")
        self.assertEqual(CommandReceipt.objects.count(), before)

    def test_work_of_a_removed_subject_finds_the_contract_only_for_the_covered_days(self):
        """MCO-5."""
        contract_id = self.create(
            cover=(CoverChange("vehicle", (str(self.medic1.pk), str(self.medic2.pk))),)
        )
        today = contract_view(self.both, VEHICLE_SCOPE, contract_id).recorded_at.date()
        early = date(2026, 1, 1)

        def found(vehicle, day):
            return len(contracts_in_force(self.both, VEHICLE_SCOPE, str(vehicle.pk), day))

        self.assertEqual(
            (found(self.medic1, early), found(self.medic1, date(2025, 12, 31))), (1, 0)
        )
        self.cover(contract_id, CoverChange("vehicle", remove=(str(self.medic1.pk),)))
        self.assertEqual((found(self.medic1, today), found(self.medic1, date(2026, 12, 1))), (1, 0))
        self.assertEqual(found(self.medic2, date(2026, 12, 1)), 1)

    def test_the_list_costs_the_same_number_of_queries_for_more_contracts(self):
        self.create()

        def queries():
            with CaptureQueriesContext(connection) as caught:
                contract_list(self.both, VEHICLE_SCOPE)
            return len(caught)

        one = queries()
        for number in range(4):
            self.share(self.create(name=f"Synthetic plan {number}"))
        # Two more at most: the names of the other module's subjects.
        self.assertLessEqual(queries(), one + 2)


class ContractRaceTests(ContractCase):
    """Two people changing one contract at once."""

    def setUp(self):
        super().setUp()
        self.contract_id = self.create()
        self.known = {"scope": VEHICLE_SCOPE, "contract_id": self.contract_id}
        groups = ("view", "contracts", "costs")
        colleague = self.person(
            "colleague", {VEHICLE_MAINTENANCE: groups, EQUIPMENT_MAINTENANCE: groups}
        )
        self.people = (self.both, colleague)

    def both_at_once(self, *calls):
        return self.together(
            *(
                (command, {**self.context(person), **self.known, **values})
                for person, (command, values) in zip(self.people, calls, strict=True)
            )
        )

    def test_two_changes_of_what_both_modules_see(self):
        calls = (
            (
                contracts.change_contract,
                {"expected_revision": 1, "text": ContractText("SERVICE", name, self.vendor_id)},
            )
            for name in ("One", "Two")
        )
        self.one_wins(self.both_at_once(*calls), "STALE_CONTRACT")
        view = contract_view(self.both, VEHICLE_SCOPE, self.contract_id)
        self.assertEqual(view.revision, 2)
        self.assertIn(view.name, ("One", "Two"))

    def test_two_renewals_for_the_same_days(self):
        renewal = {"terms": (TermChange(date(2027, 1, 1), date(2027, 12, 31)),)}
        answers = self.both_at_once(
            (contracts.save_terms, renewal), (contracts.save_terms, renewal)
        )
        self.one_wins(answers, "TERMS_OVERLAP")
        view = contract_view(self.both, VEHICLE_SCOPE, self.contract_id)
        self.assertEqual([term.number for term in view.terms], [1, 2])

    def test_two_people_each_taking_out_one_of_the_last_two_subjects(self):
        self.cover(self.contract_id, CoverChange("vehicle", (str(self.medic2.pk),)))
        calls = (
            (
                contracts.save_cover,
                {"cover": (CoverChange("vehicle", remove=(str(medic.pk),)),)},
            )
            for medic in (self.medic1, self.medic2)
        )
        self.one_wins(self.both_at_once(*calls), "NO_SUBJECT")

    def test_ending_a_contract_twice(self):
        ending = {"expected_revision": 1, "reason": "Synthetic reason"}
        answers = self.both_at_once(
            (contracts.end_contract, ending), (contracts.end_contract, ending)
        )
        self.one_wins(answers, "CONTRACT_ENDED")
