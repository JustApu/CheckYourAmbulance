"""Costs of work and the vendor that did it (SPEC 19.0.0 §11.6, issue #809)."""

import json
import re
from dataclasses import replace
from decimal import Decimal as D
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.test import override_settings

from cya.authorization.inventory_bootstrap import bootstrap_supplier_access
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.maintenance import work
from cya.maintenance.costs import (
    MAX_PARTS,
    NOTHING,
    CostRefused,
    Part,
    WorkCosts,
    as_json,
    clean_costs,
    costs_of,
    from_json,
)
from cya.maintenance.models import (
    MaintenanceWorkDraft,
    MaintenanceWorkLine,
    MaintenanceWorkVersion,
)
from cya.maintenance.tests.test_readings import day
from cya.maintenance.tests.test_work import WorkCase
from cya.maintenance.tests.test_work_pages import FORM, WorkPageCase
from cya.maintenance.vendors import service_vendors
from cya.maintenance.work_forms import costs_shown, money
from cya.routing.modules import VEHICLE_MAINTENANCE
from cya.testing.installed import requires_full_install
from cya.testing.role_http import real_collaborator_settings

BILL = WorkCosts(
    parts=(Part("Oil filter", D(2), D("12.50")), Part("Oil", D("5.5"), D(8))),
    labor_hours=D("1.5"),
    labor_cost=D(90),
    other=D(5),
    tax=D("7.25"),
    total=D(180),
    invoice="INV-SYNTHETIC-7",
)


class CostTests(WorkCase):
    """The officer records work without the costs group; the Administrator has both."""

    def newest(self):
        version = MaintenanceWorkVersion.objects.order_by("-recorded_at", "-revision").first()
        return costs_of(str(self.org.pk), [version.pk])[str(version.pk)]

    def paid(self, costs=BILL, **values):
        return self.post(actor=self.admin, costs=costs, **values)["work_id"]

    def test_unknown_is_not_zero_and_a_difference_needs_every_amount(self):
        """MCS-1, AC-60."""
        for costs, lines, difference in (
            (BILL, D("171.25"), D("8.75")),
            (replace(BILL, total=None), D("171.25"), None),
            (replace(BILL, parts=(Part("Hose", D(1), None),)), None, None),
            (replace(BILL, parts=(Part("Hose", None, D(4)),)), None, None),
            (replace(BILL, labor_cost=None), None, None),
            (replace(BILL, labor_cost=D(0)), D("81.25"), D("98.75")),
            (WorkCosts(total=D(10)), None, None),
            (WorkCosts(labor_cost=D(10), total=D(10)), D(10), D(0)),
            (NOTHING, None, None),
        ):
            with self.subTest(costs=costs):
                self.assertEqual((costs.lines_total, costs.difference), (lines, difference))
        self.assertTrue(WorkCosts(tax=D(0)))
        self.assertFalse(NOTHING)
        shown = costs_shown(WorkCosts(parts=(Part("Hose"),), tax=D(0)))
        self.assertEqual(
            (shown["parts"][0]["amount"], shown["tax"], shown["total"], shown["labor_cost"]),
            ("Unknown", "0.00", "Unknown", "Unknown"),
        )
        self.assertEqual(
            [money(D(v)) for v in ("1234.5", "0.1255", "1E+3")], ["1,234.50", "0.1255", "1,000.00"]
        )

    def test_costs_are_kept_as_entered_with_the_version(self):
        self.paid()
        self.assertEqual(self.newest(), BILL)
        self.assertEqual(from_json(json.loads(json.dumps(as_json(BILL)))), BILL)
        self.assertEqual(
            list(MaintenanceWorkLine.objects.order_by("position").values_list("kind", flat=True)),
            ["PART", "PART", "LABOR", "OTHER", "TAX", "TOTAL", "INVOICE"],
        )
        self.paid(NOTHING, text=self.text())
        self.assertEqual(MaintenanceWorkLine.objects.count(), 7)

    def test_what_is_refused(self):
        part = Part("Hose", D(1), D(1))
        for costs, field in (
            ("free", None),
            (WorkCosts(parts=[part]), None),
            (WorkCosts(parts=("Hose",)), None),
            (WorkCosts(parts=(part, Part("", D(1)))), "part_description_2"),
            (WorkCosts(parts=(part, Part(" ", D(1)))), "part_description_2"),
            (WorkCosts(parts=(replace(part, quantity=D(0)),)), "part_quantity_1"),
            (WorkCosts(parts=(replace(part, quantity=D("0.0001")),)), "part_quantity_1"),
            (WorkCosts(parts=(replace(part, unit_cost=D(-1)),)), "part_unit_cost_1"),
            (WorkCosts(parts=(part,) * (MAX_PARTS + 1)), None),
            (WorkCosts(labor_hours=D("NaN")), "labor_hours"),
            (WorkCosts(labor_cost=5), "labor_cost"),
            (WorkCosts(other=D("0.00001")), "other"),
            (WorkCosts(tax=D("Infinity")), "tax"),
            (WorkCosts(total=D(10**10)), "total"),
            (WorkCosts(invoice="1" * 201), "invoice"),
        ):
            with self.subTest(costs=str(costs)[:80]):
                self.not_done(
                    costs == WorkCosts(parts=(part,) * (MAX_PARTS + 1))
                    and "TOO_MANY_PARTS"
                    or "INVALID_COST",
                    self.paid,
                    costs,
                    error=CostRefused,
                    field=field,
                )
        # An empty line is left out, and equal numbers are one number.
        cleaned = clean_costs(WorkCosts(parts=(Part(), part), tax=D("7.0"), total=D("1E+2")))
        self.assertEqual(cleaned.parts, (part,))
        self.assertEqual((str(cleaned.tax), str(cleaned.total)), ("7", "100"))

    def test_only_the_costs_group_enters_or_changes_costs(self):
        """MCS-2: refused and audited, and what others entered stays."""
        with self.assertRaises(CommandDenied):
            self.post(costs=BILL)
        with self.assertRaises(CommandDenied):
            self.post(costs=NOTHING)
        self.assertFalse(MaintenanceWorkVersion.objects.exists())
        self.assertTrue(AuditEvent.objects.filter(outcome="DENIED").exists())
        work_id = self.paid(text=self.text())
        with self.assertRaises(CommandDenied):
            self.correct(work_id, self.text(), costs=NOTHING)
        self.correct(work_id, self.text(description="Oil only"))
        self.assertEqual(self.newest(), BILL)
        self.correct(work_id, self.text(), revision=2, actor=self.admin, costs=WorkCosts(tax=D(1)))
        self.assertEqual(self.newest(), WorkCosts(tax=D(1)))
        self.void(work_id, revision=3)
        self.assertEqual(self.newest(), WorkCosts(tax=D(1)))
        # Each version keeps its own.
        first = MaintenanceWorkVersion.objects.get(revision=1)
        self.assertEqual(costs_of(str(self.org.pk), [first.pk])[str(first.pk)], BILL)

    def test_a_draft_holds_costs_until_it_is_posted_by_anyone(self):
        def save(actor, **values):
            return self.do(
                work.save_draft,
                actor=actor,
                vehicle_id=str(self.medic1.pk),
                text=self.text(),
                **values,
            )

        with self.assertRaises(CommandDenied):
            save(self.officer, costs=BILL)
        draft_id = save(self.admin, costs=BILL)["draft_id"]
        save(self.officer, draft_id=draft_id, expected_revision=1)
        draft = MaintenanceWorkDraft.objects.get()
        self.assertEqual(from_json(draft.costs), BILL)
        self.assertFalse(MaintenanceWorkLine.objects.exists())
        self.post(self.text(), draft_id=draft_id, expected_revision=2)
        self.assertEqual(self.newest(), BILL)
        # The closed draft says what was posted, also when that was never saved.
        other = save(self.officer)["draft_id"]
        self.paid(WorkCosts(tax=D(3)), text=self.text(), draft_id=other, expected_revision=1)
        self.assertEqual(
            from_json(MaintenanceWorkDraft.objects.get(pk=other).costs), WorkCosts(tax=D(3))
        )

    def test_the_audit_says_that_costs_changed_and_never_what_they_are(self):
        """MCS-2: whoever reads the audit may not have the costs group."""
        work_id = self.paid(text=self.text())
        self.correct(work_id, self.text(), actor=self.admin, costs=replace(BILL, total=D(4321)))
        self.correct(work_id, self.text(), revision=2)
        events = AuditEvent.objects.filter(action__startswith="MAINTENANCE_WORK").order_by(
            "recorded_at", "id"
        )
        flags = [
            [e.new_snapshot["values"].get(name) for name in ("costs_recorded", "costs_changed")]
            for e in events
        ]
        self.assertCountEqual(flags, [[True, None], [None, True], [None, False]])
        kept = json.dumps([[e.prior_snapshot, e.new_snapshot] for e in events])
        for secret in ("SYNTHETIC-7", "Oil filter", "4321", "7.25", "12.5"):
            self.assertNotIn(secret, kept)

    def test_a_repeat_with_other_costs_is_another_request(self):
        context = self.context(self.admin)
        values = {"vehicle_id": str(self.medic1.pk), "text": self.text(), **context}
        one = work.post_work(costs=WorkCosts(tax=D("7.00")), **values)
        values["request_attempt_id"] = str(uuid4())
        two = work.post_work(costs=WorkCosts(tax=D(7)), **values)
        self.assertEqual((two.operation_reused, two.body), (False, one.body))
        # The page refuses an operation id that comes back with another request.
        self.assertTrue(work.post_work(costs=WorkCosts(tax=D(8)), **values).operation_reused)
        self.assertEqual(MaintenanceWorkLine.objects.count(), 1)

    def test_the_database_keeps_the_lines(self):
        work_id = self.paid(text=self.text())
        first = MaintenanceWorkVersion.objects.get()
        for change in (
            MaintenanceWorkLine.objects.all().delete,
            lambda: MaintenanceWorkLine.objects.update(position=9),
        ):
            with self.assertRaisesMessage(DatabaseError, "append-only"), transaction.atomic():
                change()

        def line(message, **values):
            with (
                self.subTest(values=values),
                self.assertRaisesMessage(DatabaseError, message),
                transaction.atomic(),
            ):
                MaintenanceWorkLine.objects.create(
                    organization=self.org, version=first, position=20, **values
                )

        line("one cost of each kind", kind="TAX", amount=D(1))
        self.paid(NOTHING, text=self.text())
        first = MaintenanceWorkVersion.objects.exclude(pk=first.pk).get()
        for values in (
            {"kind": "PART"},
            {"kind": "PART", "description": "x", "amount": D(1)},
            {"kind": "LABOR"},
            {"kind": "OTHER"},
            {"kind": "INVOICE", "description": " "},
            {"kind": "GIFT", "amount": D(1)},
        ):
            line("maint_work_l", **values)
        line("maint_work_l_amounts", kind="PART", description="x", unit_cost=D(-1))
        first = MaintenanceWorkVersion.objects.get(work_id=work_id)
        self.correct(work_id, self.text())
        line("newest version", kind="PART", description="Late")


@requires_full_install
@override_settings(**real_collaborator_settings())
class CostPageTests(WorkPageCase):
    """The officer has no costs group; ``admin`` has."""

    def setUp(self):
        super().setUp()
        bootstrap_supplier_access(str(self.org.pk))
        self.boss = self.harness.sign_in("admin")[0]

    PARTS = {
        "part_description": ["Oil filter", "", "Hose"],
        "part_quantity": ["2", "", "1"],
        "part_unit_cost": ["1,250.5", "", ""],
        "labor_hours": "1.5",
        "labor_cost": "90",
        "total": "2,600",
        "invoice": "INV-7 <b>",
    }

    def vendor(self, name="Synthetic Garage"):
        self.boss.post(
            "/inventory/suppliers/",
            {
                "csrfmiddlewaretoken": self.boss.cookies["csrftoken"].value,
                "operation_id": str(uuid4()),
                "name": name,
                "service_vendor_shown": "1",
                "service_vendor": "1",
            },
        )
        return next(row["id"] for row in service_vendors(str(self.org.pk)) if row["name"] == name)

    def retire(self, vendor_id):
        self.boss.post(
            f"/inventory/suppliers/{vendor_id}/",
            {
                "csrfmiddlewaretoken": self.boss.cookies["csrftoken"].value,
                "operation_id": str(uuid4()),
                "action": "set_active",
                "revision": "1",
                "active": "0",
            },
        )
        self.assertFalse(service_vendors(str(self.org.pk))[0]["active"])

    def record(self, client=None, **values):
        url = self.url("work-new", self.medic1.pk)
        answer = self.post(url, {**FORM, "odometer": "", **values}, client=client or self.boss)
        self.assertEqual(answer.status_code, 302, answer.content.decode()[:3000])
        return answer["Location"].partition("?")[0].rstrip("/").rpartition("/")[2]

    def test_costs_are_recorded_and_shown_only_to_the_costs_group(self):
        """AC-58, AC-60, MCS-2."""
        work_id = self.record(**self.PARTS)
        page = self.boss.get(self.url("work", work_id))
        for text in ("2,501.00", "1,250.50", "INV-7 &lt;b&gt;", "2,600.00", "Unknown"):
            self.assertContains(page, text)
        self.assertContains(page, "cannot be added up")
        for name in ("work", "work-correct"):
            other = self.client.get(self.url(name, work_id))
            self.assertContains(other, "Costs are not shown to you.")
            for text in ("INV-7", "Oil filter", "2,600", "2600", "1250.5", "costs_shown"):
                self.assertNotContains(other, text)
        # A correction by someone without costs keeps them, and the page says so.
        self.assertContains(self.client.get(self.url("work-correct", work_id)), "stay as they are")
        change = {**FORM, "odometer": "", "reason": "Wording", "do": "", "description": "New words"}
        self.assertEqual(self.post(self.url("work-correct", work_id), change).status_code, 302)
        self.assertContains(self.boss.get(self.url("work", work_id)), "2,501.00")
        # Fields sent anyway are refused, not dropped.
        forged = self.post(self.url("work-correct", work_id), {**change, "costs_shown": "1"})
        self.assertEqual(forged.status_code, 403)

    def test_a_correction_starts_from_the_costs_and_can_empty_them(self):
        work_id = self.record(**self.PARTS)
        url = self.url("work-correct", work_id)
        page = self.boss.get(url).content.decode()
        for name, value in (
            ("part_unit_cost", "1250.5"),
            ("part_description", "Hose"),
            ("labor_hours", "1.5"),
            ("total", "2600"),
        ):
            self.assertRegex(page, rf'name="{name}" value="{re.escape(value)}"')
        change = {**FORM, "odometer": "", "reason": "Not ours", "do": ""}
        self.assertEqual(self.post(url, change, client=self.boss).status_code, 302)
        page = self.boss.get(self.url("work", work_id))
        self.assertContains(page, "No costs were entered.")
        self.assertContains(page, "Costs in this version")

    def test_more_part_lines_and_a_wrong_amount_keep_what_was_typed(self):
        url = self.url("work-new", self.medic1.pk)
        for form, status in (({"do": "parts"}, 200), ({"tax": "1.2.3"}, 400)):
            answer = self.post(url, {**FORM, **self.PARTS, **form}, client=self.boss)
            self.assertEqual(answer.status_code, status)
            page = answer.content.decode()
            self.assertIn('value="1,250.5"', page)
            self.assertIn("Oil &lt;b&gt;and", page)
            self.assertEqual(page.count('name="part_quantity"'), 6 if status == 200 else 3)
        self.assertContains(answer, "Enter the tax as a number", status_code=400)
        wrong = {**self.PARTS, "part_quantity": ["2", "", "none"]}
        answer = self.post(url, {**FORM, **wrong}, client=self.boss)
        self.assertContains(answer, "Part line 3: Enter the quantity", status_code=400)
        self.assertRegex(
            answer.content.decode(), r'aria-label="Quantity of part 3" aria-invalid="true"'
        )
        # A changed form with uneven lines is refused rather than guessed at.
        uneven = {**self.PARTS, "part_quantity": ["2"]}
        self.assertEqual(self.post(url, {**FORM, **uneven}, client=self.boss).status_code, 400)
        self.assertFalse(MaintenanceWorkVersion.objects.exists())
        # Correcting: more lines are asked for without a reason, and nothing is saved.
        work_id = self.record()
        more = self.post(
            self.url("work-correct", work_id), {**FORM, **self.PARTS, "do": "parts"}, self.boss
        )
        self.assertEqual(more.content.decode().count('name="part_quantity"'), 6)
        self.assertEqual(MaintenanceWorkVersion.objects.count(), 1)

    def test_a_draft_shows_costs_only_to_the_costs_group(self):
        self.record(do="draft", **self.PARTS)
        draft = MaintenanceWorkDraft.objects.get()
        url = self.url("draft", draft.pk)
        self.assertContains(self.boss.get(url), "INV-7")
        page = self.client.get(url)
        self.assertNotContains(page, "INV-7")
        self.assertContains(page, "stay as they are")
        self.post(url, {**FORM, "odometer": "", "do": "post"})
        self.assertContains(self.boss.get(url), "INV-7")
        self.assertNotContains(self.client.get(url), "INV-7")
        work_id = MaintenanceWorkVersion.objects.get().work_id
        self.assertContains(self.boss.get(self.url("work", work_id)), "INV-7")

    def test_a_vendor_is_chosen_and_stays_on_the_record(self):
        """MVN-1."""
        self.assertNotContains(self.client.get(self.url("work-new", self.medic1.pk)), "vendor<")
        vendor_id = self.vendor()
        by_vendor = {"vendor": vendor_id, "performed_by": ""}
        url = self.url("work-new", self.medic1.pk)
        both = self.post(url, {**FORM, "vendor": vendor_id})
        self.assertContains(both, "not both", status_code=400)
        self.assertContains(both, f'value="{vendor_id}" selected', status_code=400)
        for bad in ("x", str(uuid4())):
            answer = self.post(url, {**FORM, **by_vendor, "vendor": bad})
            self.assertContains(answer, "Choose the vendor again", status_code=400)
        work_id = self.record(self.client, **by_vendor)
        self.record(self.client, do="draft", **by_vendor)
        draft_url = self.url("draft", MaintenanceWorkDraft.objects.get().pk)
        for page in (self.url("work", work_id), self.url("work-list"), draft_url):
            self.assertContains(self.client.get(page), "Synthetic Garage")
        self.retire(vendor_id)
        self.assertNotContains(self.client.get(url), "Synthetic Garage")
        self.assertContains(
            self.post(url, {**FORM, **by_vendor}), "no longer in use", status_code=400
        )
        self.assertContains(self.client.get(self.url("work", work_id)), "Synthetic Garage")
        # The record that names it can still be corrected, and its draft saved, but not posted.
        correct = self.url("work-correct", work_id)
        self.assertContains(self.client.get(correct), "Synthetic Garage (no longer in use)")
        change = {**FORM, **by_vendor, "odometer": "", "reason": "Wording", "do": ""}
        self.assertEqual(self.post(correct, change).status_code, 302)
        saved = {**FORM, **by_vendor, "odometer": ""}
        self.assertEqual(self.post(draft_url, {**saved, "do": "draft"}).status_code, 302)
        self.assertEqual(self.post(draft_url, saved).status_code, 400)

    def test_a_vendor_that_is_only_a_supplier_now_cannot_be_chosen(self):
        vendor_id = self.vendor()
        self.boss.post(
            f"/inventory/suppliers/{vendor_id}/",
            {
                "csrfmiddlewaretoken": self.boss.cookies["csrftoken"].value,
                "operation_id": str(uuid4()),
                "action": "update",
                "revision": "1",
                "name": "Synthetic Garage",
                "service_vendor_shown": "1",
            },
        )
        self.assertEqual(service_vendors(str(self.org.pk)), [])
        with self.assertRaises(work.WorkRefused) as caught:
            self.do(
                work.post_work,
                vehicle_id=str(self.medic1.pk),
                text=self.text(day(1, 10), vendor_id=vendor_id, performed_by=""),
            )
        self.assertEqual(caught.exception.reason_code, "VENDOR_NOT_FOUND")

    def test_losing_the_costs_group_hides_them_at_once(self):
        work_id = self.record(**self.PARTS)
        groups = self.groups_of(VEHICLE_MAINTENANCE, "VEHICLE_OFFICER")
        self.set_groups(VEHICLE_MAINTENANCE, "VEHICLE_OFFICER", *groups, "costs")
        self.assertContains(self.client.get(self.url("work", work_id)), "INV-7")
        self.set_groups(VEHICLE_MAINTENANCE, "VEHICLE_OFFICER", *groups)
        self.assertNotContains(self.client.get(self.url("work", work_id)), "INV-7")
