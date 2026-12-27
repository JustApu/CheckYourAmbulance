"""The due list, rule and setup pages (SPEC 19.0.0 MDUE-7, MAZ-4, AC-57(3))."""

import re
from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.test import override_settings
from django.urls import reverse

from cya.accounts.models import Organization
from cya.checklists.models import Vehicle
from cya.core.models import AuditEvent
from cya.maintenance import rules
from cya.maintenance.due_list import current_versions
from cya.maintenance.models import MaintenanceRuleVersion, MaintenanceTemplate
from cya.maintenance.rules import Start
from cya.maintenance.tests.test_rules import OIL, START, YEARLY, RuleCase
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE, test_agency_modules
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

HOME = "/vehicle-maintenance/"
SETUP = f"{HOME}setup/"
FORM = {
    "name": "Oil and filter",
    "time_amount": "6",
    "time_unit": "months",
    "distance_amount": "5,000",
    "distance_unit": "mi",
    "start_on": "2026-01-31",
    "start_odometer": "41000.5",
}


@override_settings(**real_collaborator_settings())
class RulePageTests(RuleCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)
        self.client = self.harness.sign_in("officer")[0]

    def post(self, url, data, client=None, form=0):
        """Post as a person does: with the hidden fields the page's form rendered."""
        client = client or self.client
        page = client.get(url).content.decode()
        body = [f for f in re.findall(r"<form.*?</form>", page, re.S) if "csrf" in f]
        body = [f for f in body if 'name="operation_id"' in f][form]
        hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', body))
        return client.post(url, {**hidden, **data})

    def url(self, page, *args, module="vehicle"):
        return reverse(f"{module}-maintenance-{page}", args=args)

    def test_a_person_adds_changes_ends_and_restarts_a_rule(self):
        new = self.url("rule-new", self.medic1.pk)
        answer = self.post(new, FORM)
        version = MaintenanceRuleVersion.objects.get()
        page = self.url("rule", version.rule_id)
        self.assertRedirects(answer, f"{page}?saved=1")
        self.assertEqual(
            (version.distance_amount, version.start_odometer), (Decimal("5000"), Decimal("41000.5"))
        )
        self.assertContains(
            self.client.get(page), "Every 6 months or 5,000 mi, whichever comes first"
        )
        change = self.url("rule-change", version.rule_id)
        self.assertContains(self.client.get(change), 'value="41000.5"')
        changed = {**FORM, "name": "Oil", "distance_margin": "250", "fixed_calendar": "1"}
        self.assertRedirects(self.post(change, changed), f"{page}?saved=1")
        words = "Own warning: 250 mi before. Kept to planned dates."
        self.assertContains(self.client.get(page), words, 2)
        self.assertRedirects(self.post(page, {"reason": "Sold"}), f"{page}?saved=1")
        ended = self.client.get(page)
        for words in ("Ended: Sold", "Restart", "Changed", "Added"):
            self.assertContains(ended, words)
        self.assertNotContains(self.client.get(HOME), page)
        self.assertNotContains(self.client.get(change), "41000.5")
        self.assertRedirects(self.post(change, FORM), f"{page}?saved=1")
        self.assertContains(self.client.get(HOME), page)

    def test_a_refused_form_says_why_and_keeps_what_was_typed(self):
        new = self.url("rule-new", self.medic1.pk)
        cases = (
            ("Enter a name", {"name": ""}),
            ("whole number for the time", {"time_amount": "six"}),
            ("a distance above zero", {"distance_amount": "0"}),
            ("a distance above zero", {"distance_amount": "1,5"}),
            ("must be shorter", {"distance_margin": "5000"}),
            ("Enter the date", {"start_on": "31 January"}),
            ("day that has not come", {"start_on": "2199-01-01"}),
            ("at least one interval", {"time_amount": "", "distance_amount": ""}),
            ("Check the form", {"operation_id": "x"}),
        )
        for words, change in cases:
            with self.subTest(change=change):
                page = self.post(new, {**FORM, "instructions": "Use 5W-30", **change})
                self.assertContains(page, words, status_code=400)
                self.assertContains(page, "Nothing was changed.", status_code=400)
                self.assertContains(page, "Use 5W-30", status_code=400)
        self.assertFalse(MaintenanceRuleVersion.objects.exists())

    def test_a_page_opened_before_another_change_is_refused(self):
        rule_id = self.rule()
        change = self.url("rule-change", rule_id)
        self.do(
            rules.change_rule,
            rule_id=rule_id,
            expected_revision=1,
            text=replace(OIL, name="Oil"),
            start=START,
        )
        for url, data in ((change, FORM), (self.url("rule", rule_id), {"reason": "Sold"})):
            with self.subTest(url=url):
                page = self.post(url, {**data, "revision": "1"})
                self.assertContains(page, "Someone else changed this rule", status_code=409)
        # The form keeps its old revision, so pressing Save again does not overwrite the change.
        page = self.post(change, {**FORM, "revision": "1"})
        self.assertContains(page, 'name="revision" value="1"', status_code=409)
        self.assertEqual(self.current(rule_id).revision, 2)

    def test_the_due_list_shows_and_filters_what_is_due(self):
        self.reading(self.medic1, 46100)
        self.rule(start=Start(date(2026, 1, 31), odometer=Decimal("41000")))
        self.rule(replace(YEARLY, name="<b>Yearly</b>", time_amount=90), vehicle=self.medic2)
        page = self.client.get(HOME)
        self.assertContains(page, "Overdue: due at 46,000 mi.")
        self.assertContains(page, "Latest reading 46,100 mi on")
        self.assertContains(page, "&lt;b&gt;Yearly&lt;/b&gt;")
        self.assertContains(page, "2 of 2 rules")
        for query, found in (
            ({"state": "overdue"}, 1),
            ({"state": "not_due"}, 1),
            ({"vehicle": str(self.medic2.pk)}, 1),
            ({"rule": "Oil and filter", "state": "not_due"}, 0),
            ({"state": "nonsense", "page": "x"}, 0),
        ):
            with self.subTest(query=query):
                self.assertContains(self.client.get(HOME, query), f"{found} of 2 rules")

    def test_unknown_usage_says_what_to_enter(self):
        """MDUE-4."""
        rule_id = self.rule(replace(OIL, time_amount=None, time_unit=None))
        page = self.url("rule", rule_id)
        self.assertContains(self.client.get(page), "reading at the starting point is not known")
        self.reading(self.medic1, 80000, unit="km")
        self.assertContains(self.client.get(page), "in another unit than the rule")
        self.assertContains(self.client.get(self.url("vehicle", self.medic1.pk)), "80,000 km")

    def test_a_template_is_made_applied_to_two_vehicles_and_taken_out_of_use(self):
        self.reading(self.medic2, 80000, unit="km")
        self.assertRedirects(self.post(self.url("template-new"), FORM), f"{SETUP}?saved=1")
        key = MaintenanceTemplate.objects.get().template_key
        apply = self.url("apply", key)
        one, two = str(self.medic1.pk), str(self.medic2.pk)
        self.assertContains(
            self.client.get(apply, {"choose": "1"}), "Choose at least", status_code=400
        )
        chosen = f"{apply}?vehicle={one}&vehicle={two}"
        page = self.client.get(chosen)
        self.assertContains(page, "readings are in kilometers, and the template is in miles", 1)
        data = {
            "vehicle": [one, two],
            f"start_on-{one}": "2026-01-31",
            f"start_on-{two}": "2026-02-28",
        }
        refused = self.post_to(chosen, apply, data)
        self.assertContains(refused, "No rule was added", status_code=400)
        self.assertContains(refused, 'value="2026-02-28"', status_code=400)
        self.assertFalse(MaintenanceRuleVersion.objects.exists())
        data[f"distance-{two}"] = "8000"
        self.assertRedirects(self.post_to(chosen, apply, data), f"{HOME}?saved=1")
        self.assertEqual(
            {
                v.rule.vehicle_id: (v.distance_amount, v.distance_unit)
                for v in current_versions(str(self.org.pk))
            },
            {one: (Decimal("5000"), "mi"), two: (Decimal("8000"), "km")},
        )
        template = self.url("template", key)
        self.assertRedirects(self.post(template, {}, form=1), f"{SETUP}?saved=1")
        self.assertEqual(self.client.get(apply).status_code, 404)
        self.assertNotContains(self.client.get(SETUP), apply)
        page = self.post(template, {**FORM, "revision": "1"})
        self.assertContains(page, "Someone else changed this template", status_code=409)
        page = self.post(template, {"revision": "1"}, form=1)
        self.assertContains(page, "Someone else changed this template", status_code=409)
        self.assertContains(page, 'value="Oil and filter"', status_code=409)

    def post_to(self, page_url, url, data):
        page = self.client.get(page_url).content.decode()
        form = re.findall(r'<form method="post" action="[^"]*apply.*?</form>', page, re.S)[0]
        names = ("csrfmiddlewaretoken", "operation_id", "revision")
        hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form))
        return self.client.post(url, {**{name: hidden[name] for name in names}, **data})

    def test_a_vehicle_that_cannot_be_chosen_is_not_quietly_left_out(self):
        key = self.template()
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = self.vehicle("Foreign", other)
        apply = self.url("apply", key)
        chosen = f"{apply}?vehicle={self.medic1.pk}"
        for vehicle_id in (str(foreign.pk), str(uuid4()), "x"):
            data = {"vehicle": [str(self.medic1.pk), vehicle_id]}
            page = self.post_to(chosen, apply, data)
            self.assertContains(page, "no longer available", status_code=409)
            self.assertNotContains(page, "Foreign", status_code=409)
        self.assertFalse(MaintenanceRuleVersion.objects.exists())

    def test_the_agencys_warnings_are_set(self):
        margins = {"time_margin_days": "14", "margin_mi": "250", "margin_km": "400"}
        page = self.post(SETUP, {**margins, "margin_hours": "ten"})
        self.assertContains(page, "warning in engine hours", status_code=400)
        self.assertContains(page, 'value="ten"', status_code=400)
        page = self.post(SETUP, {**margins, "time_margin_days": "", "margin_hours": "10"})
        self.assertContains(page, "whole days", status_code=400)
        answer = self.post(SETUP, {**margins, "margin_hours": "10"})
        self.assertRedirects(answer, f"{SETUP}?saved=1")
        revision, saved = rules.current_margins(str(self.org.pk), VEHICLE_MAINTENANCE)
        self.assertEqual((revision, saved.margin_hours), (1, Decimal("10")))

    def test_equipment_templates_have_time_only(self):
        admin = self.harness.sign_in("admin")[0]
        new = self.url("template-new", module="equipment")
        self.assertNotContains(admin.get(new), "distance_amount")
        page = self.post(new, FORM, client=admin)
        self.assertContains(page, "a time interval only", status_code=400)
        data = {"name": "Yearly check", "time_amount": "1", "time_unit": "years"}
        setup = self.url("setup", module="equipment")
        self.assertRedirects(self.post(new, data, client=admin), f"{setup}?saved=1")
        self.assertContains(admin.get(setup), "Every year")
        row = MaintenanceTemplate.objects.get()
        self.assertEqual(row.module, EQUIPMENT_MAINTENANCE)
        # A template of one module is not found in the other.
        self.assertEqual(admin.get(self.url("template", row.template_key)).status_code, 404)

    def pages(self):
        rule_id, key = self.rule(), self.template()
        daily = [
            HOME,
            self.url("vehicles"),
            self.url("vehicle", self.medic1.pk),
            self.url("rule", rule_id),
        ]
        manage = [
            self.url("rule-new", self.medic1.pk),
            self.url("rule-change", rule_id),
            SETUP,
            self.url("template-new"),
            self.url("template", key),
            self.url("apply", key),
        ]
        return daily, manage

    def test_each_page_needs_its_permission_and_setup_is_not_offered_without_it(self):
        """MAZ-4, MDUE-7."""
        daily, manage = self.pages()
        supervisor, viewer = self.harness.sign_in("supervisor")
        crew, _user = self.harness.sign_in("crew")
        denied = AuditEvent.objects.filter(actor_user=viewer, outcome="DENIED")
        for url in daily:
            with self.subTest(url=url):
                page = supervisor.get(url)
                self.assertEqual((page.status_code, crew.get(url).status_code), (200, 403))
                for link in manage[:3]:
                    self.assertNotContains(page, f'href="{link}"')
        for url in manage:
            with self.subTest(url=url):
                before = denied.count()
                self.assertEqual(supervisor.get(url).status_code, 403)
                self.assertEqual(supervisor.post(url, FORM).status_code, 403)
                self.assertGreater(denied.count(), before)
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(supervisor.post(daily[3], {"reason": "No"}).status_code, 403)

    def test_every_page_is_gone_without_the_module_and_for_unknown_records(self):
        """AC-57(3), and another agency's records are not found."""
        daily, manage = self.pages()
        admin = self.harness.sign_in("admin")[0]
        only = {EQUIPMENT_MAINTENANCE}
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            for url in (*daily, *manage):
                with self.subTest(url=url):
                    self.assertEqual(admin.get(url).status_code, 404)
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = self.vehicle("Foreign", other).pk
        for page, record in (
            ("vehicle", foreign),
            ("rule-new", foreign),
            ("rule", uuid4()),
            ("rule-change", uuid4()),
            ("template", uuid4()),
            ("apply", uuid4()),
        ):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(self.url(page, record)).status_code, 404)

    def test_the_empty_pages_offer_the_next_step(self):
        supervisor = self.harness.sign_in("supervisor")[0]
        self.assertContains(self.client.get(HOME), SETUP)
        self.assertContains(supervisor.get(HOME), "Someone who may manage rules adds them.")
        Vehicle.objects.all().update(active=False)
        self.assertContains(supervisor.get(HOME), "Add or check vehicles")
