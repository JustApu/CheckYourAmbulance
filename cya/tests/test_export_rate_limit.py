"""Application-level rate limit on configuration export and template downloads (issue #378)."""

import uuid

from django.test import Client, TestCase, override_settings

from cya.accounts.ratelimit import LIMITER

ROUTES = [
    "/administration/kits/export.json",
    "/administration/kits/template.json",
    "/administration/vehicle-files/template.json",
    f"/administration/vehicle-files/{uuid.uuid4()}/export.json",
]


@override_settings(CYA_EXPORT_RATE_LIMIT=2, CYA_EXPORT_RATE_WINDOW_SECONDS=60)
class ExportRateLimitTests(TestCase):
    def setUp(self):
        LIMITER.reset()
        self.addCleanup(LIMITER.reset)

    def test_each_route_answers_429_over_its_limit(self):
        for path in ROUTES:
            with self.subTest(path=path):
                client = Client()
                first, second, third = (client.get(path) for _ in range(3))
                # Under the limit the view runs as before: no session, so sign-in redirect.
                self.assertEqual(first.status_code, 302)
                self.assertEqual(second.status_code, 302)
                self.assertEqual(third.status_code, 429)
                self.assertTrue(third["Retry-After"].isdigit())
                self.assertIn("Too many downloads", third.content.decode())

    def test_each_route_keeps_its_own_counter(self):
        client = Client()
        for _ in range(3):
            client.get(ROUTES[0])
        self.assertEqual(client.get(ROUTES[0]).status_code, 429)
        self.assertEqual(client.get(ROUTES[1]).status_code, 302)

    def test_client_supplied_address_headers_do_not_reset_the_count(self):
        client = Client()
        statuses = [
            client.get(
                ROUTES[0],
                HTTP_X_FORWARDED_FOR=f"192.0.2.{n}",
                HTTP_X_REAL_IP=f"198.51.100.{n}",
            ).status_code
            for n in range(1, 5)
        ]
        self.assertEqual(statuses, [302, 302, 429, 429])

    @override_settings(CYA_SIGNIN_RATE_LIMIT=1000)
    def test_the_sign_in_limit_is_separate_and_unchanged(self):
        client = Client()
        for _ in range(3):
            client.get(ROUTES[0])
        self.assertNotEqual(client.get("/auth/login/").status_code, 429)
