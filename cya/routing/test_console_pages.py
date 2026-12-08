"""Console result pages rendered from routing/message.html (#438).

Each has exactly one <h1> (the shell prints the title), escapes what it shows, and keeps its
status and reference.
"""

from django.test import RequestFactory, SimpleTestCase

from cya.routing import admin_views


class ConsoleMessagePageTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get("/system-admin/")

    def test_each_result_page_has_one_heading_and_its_reference(self):
        pages = {
            "unavailable": (admin_views._unavailable(self.request, "ref-1"), 503),
            "refused": (
                admin_views._message(
                    self.request,
                    "System sign-in refused",
                    [admin_views.REFUSED],
                    reference="ref-2",
                    status=403,
                ),
                403,
            ),
            "signed in": (
                admin_views._message(
                    self.request,
                    "Signed in",
                    [],
                    link={"href": "/system-admin/", "text": "Continue"},
                    refresh_to="/system-admin/",
                ),
                200,
            ),
        }
        for name, (response, status) in pages.items():
            with self.subTest(page=name):
                html = response.content.decode()
                self.assertEqual(response.status_code, status)
                self.assertEqual(html.count("<h1"), 1)
                self.assertEqual(response["Cache-Control"], "no-store")
        self.assertIn("<p>Reference: ref-1</p>", pages["unavailable"][0].content.decode())
        self.assertIn(
            '<p><a href="/system-admin/">Continue</a></p>', pages["signed in"][0].content.decode()
        )

    def test_what_a_result_page_shows_is_escaped(self):
        html = admin_views._message(
            self.request, "Title", ["<b>line</b>"], reference="<i>ref</i>"
        ).content.decode()
        self.assertIn("&lt;b&gt;line&lt;/b&gt;", html)
        self.assertIn("&lt;i&gt;ref&lt;/i&gt;", html)
        self.assertNotIn("<b>line</b>", html)
