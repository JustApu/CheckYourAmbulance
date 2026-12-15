"""The kit and cabinet audits administration page over HTTP (issue #608)."""

import re
import uuid
from datetime import timedelta

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from cya.seals.audit_programs import end_audit_program, exempt_from_audits, set_audit_program
from cya.seals.audit_selection import select_audits
from cya.seals.models import KitAuditExemption, KitAuditProgram, KitAuditSelection
from cya.seals.tests.audit_support import AuditCase
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

URL = "/administration/seal-audits/"


@override_settings(**real_collaborator_settings())
class AuditProgramPageTests(AuditCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)

    def csrf(self, client):
        page = client.get(URL)
        return re.search(
            r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()
        ).group(1)

    def post(self, client, **fields):
        fields.setdefault("operation_id", str(uuid.uuid4()))
        return client.post(URL, {"csrfmiddlewaretoken": self.csrf(client), **fields})

    def test_crew_is_refused(self):
        client, _ = self.harness.sign_in("crew")
        self.assertEqual(client.get(URL).status_code, 403)

    def test_a_supervisor_sets_up_changes_ends_and_exempts(self):
        kit_id = self.defined_kit("Page kit")
        client, _ = self.harness.sign_in("supervisor")
        page = client.get(URL)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Kit and cabinet audits")
        self.assertContains(page, "Synthetic audit kit")
        self.assertContains(page, "Page kit")
        made = self.post(
            client,
            action="SET",
            subject="KIT_DEFINITION",
            kit_definition_id=self.definition,
            mode="RANDOM",
            period_days="30",
            amount_kind="PERCENT",
            amount="20",
        )
        self.assertEqual(made.status_code, 302)
        program = KitAuditProgram.objects.get()
        self.assertEqual((program.mode, program.select_percent), ("RANDOM", 20))
        refused = self.post(
            client,
            action="SET",
            subject="KIT_DEFINITION",
            kit_definition_id=self.definition,
            mode="RANDOM",
            period_days="30",
        )
        self.assertEqual(refused.status_code, 400)
        self.assertContains(refused, "Nothing was changed", status_code=400)
        ended = self.post(client, action="END", program_id=str(program.program_id))
        self.assertEqual(ended.status_code, 302)
        self.assertFalse(KitAuditProgram.objects.get(revision=2).active)
        exempted = self.post(
            client, action="EXEMPT", subject=f"kit:{kit_id}", days="10", reason="At the vendor"
        )
        self.assertEqual(exempted.status_code, 302)
        self.assertEqual(str(KitAuditExemption.objects.get().kit_id), kit_id)
        page = client.get(URL + "?saved=EXEMPT")
        self.assertContains(page, "Exemption recorded.")
        self.assertContains(page, "At the vendor")
        self.assertContains(page, "Ended programs")

    def add_rows(self, count, start=0):
        for n in range(start, start + count):
            program_id = set_audit_program(
                subject="CABINETS", mode="PERIODIC", period_days=7 + n, **self.program_context()
            ).body["program_id"]
            if n % 2:
                end_audit_program(program_id=program_id, **self.program_context(self.admin))
            kit_id = self.defined_kit(f"Exempt {n}")
            exempt_from_audits(kit_id=kit_id, reason=f"Away {n}", days=5, **self.program_context())

    def test_the_page_reads_a_fixed_number_of_queries(self):
        # Review of #608: programs and exemptions are read with what the template shows, so the
        # page does not grow by a query per row, and set/end churn cannot make it fail.
        client, _ = self.harness.sign_in("supervisor")
        self.add_rows(2)
        with CaptureQueriesContext(connection) as few:
            self.assertEqual(client.get(URL).status_code, 200)
        self.add_rows(4, start=2)
        with CaptureQueriesContext(connection) as more:
            page = client.get(URL)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Away 5")
        self.assertEqual(len(more), len(few))

    def test_a_program_keeps_its_period_on_the_page(self):
        client, _ = self.harness.sign_in("supervisor")
        program_id = set_audit_program(
            subject="CABINETS", mode="PERIODIC", period_days=7, **self.program_context()
        ).body["program_id"]
        refused = self.post(
            client,
            action="SET",
            program_id=program_id,
            subject="CABINETS",
            mode="PERIODIC",
            period_days="14",
        )
        self.assertContains(refused, "start a new program for a different period", status_code=400)
        self.assertEqual(KitAuditProgram.objects.count(), 1)

    def test_a_selection_explains_how_it_was_made(self):
        kit_id = self.defined_kit("Explained kit")
        self.clock.set(self.clock.now + timedelta(days=40))
        self.synthetic_reseal(kit_id=kit_id)
        self.clock.set(self.clock.now + timedelta(days=40))
        set_audit_program(
            subject="KIT_DEFINITION",
            kit_definition_id=self.definition,
            mode="RANDOM",
            period_days=30,
            select_count=1,
            **self.program_context(),
        )
        select_audits(str(self.org.pk))
        selection = KitAuditSelection.objects.get()
        client, _ = self.harness.sign_in("supervisor")
        self.assertContains(client.get(URL), f"selections/{selection.pk}/")
        page = client.get(f"{URL}selections/{selection.pk}/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Explained kit")
        self.assertContains(page, selection.seed)
        self.assertContains(page, "<td>40</td>", html=False)
        self.assertEqual(client.get(f"{URL}selections/{uuid.uuid4()}/").status_code, 404)
        crew, _ = self.harness.sign_in("crew")
        self.assertEqual(crew.get(f"{URL}selections/{selection.pk}/").status_code, 403)
