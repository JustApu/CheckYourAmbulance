"""Another agency cannot reach a paper-entry batch (issue #333).

The main isolation suite's fixture uses a shared checklist template, and a paper-entry batch needs
a vehicle-owned checklist, so the routes that take a `batch_id` are probed here, on the paper
fixture, with a real batch of agency A. Agency B's user holds every role.
"""

import json
from uuid import uuid4

from django.test import override_settings

from cya.paper.tests.support import PaperCheckCase
from cya.testing.agency_case import other_agency
from cya.testing.role_http import real_collaborator_settings
from cya.tests.test_cross_organization_isolation import (
    organization_rows,
    routes,
    signed_in_client,
)


@override_settings(**real_collaborator_settings())
class PaperBatchIsolationTests(PaperCheckCase):
    def setUp(self):
        super().setUp()
        self.batch_id = self.batch()
        _other, user = other_agency()
        self.foreign = signed_in_client(user)
        self.assertEqual(self.foreign.get("/").status_code, 200, "B's user is signed in")
        self.token = self.foreign.cookies["csrftoken"].value

    def answer(self, route, batch_id):
        path = "/" + route.replace("<str:batch_id>", batch_id)
        response = self.foreign.get(path)
        if response.status_code == 405:
            response = self.foreign.post(
                path,
                data=json.dumps(
                    {"operation_id": str(uuid4()), "explanation": "Synthetic cross-agency probe."}
                ),
                content_type="application/json",
                HTTP_X_CSRFTOKEN=self.token,
            )
        code = None
        if response.get("Content-Type", "").startswith("application/json"):
            code = response.json().get("code")
        return response.status_code, code

    def test_another_agencys_batch_looks_unknown_and_nothing_changes(self):
        batch_routes = [route for route, _n, ps in routes() if "batch_id" in ps]
        self.assertEqual(len(batch_routes), 3, "the batch page, its seals page and invalidation")
        before = organization_rows(self.org.pk)
        for route in batch_routes:
            foreign = self.answer(route, self.batch_id)
            unknown = self.answer(route, str(uuid4()))
            with self.subTest(route=route, foreign=foreign, unknown=unknown):
                self.assertEqual(foreign, unknown, "A's batch answers like an unknown id")
                # A not-found denial, never an error that would hide what was reached.
                expected = (404, "NOT_FOUND") if route.startswith("api/") else (404, None)
                self.assertEqual(foreign, expected)
        self.assertEqual(organization_rows(self.org.pk), before, "agency A's rows are unchanged")
