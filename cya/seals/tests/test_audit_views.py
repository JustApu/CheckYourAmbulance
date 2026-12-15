"""The kit and cabinet audits administration page over HTTP (issue #608)."""

import re
import uuid

from django.test import override_settings

from cya.seals.models import KitAuditExemption, KitAuditProgram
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
