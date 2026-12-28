"""The Purchasing page and the setup of its lists (SPEC 20.0.0 PAL-1, PAL-4, PAZ-5, AC-63(2))."""

import re
from html.parser import HTMLParser
from uuid import uuid4

from django.test import Client, override_settings
from django.urls import reverse

from cya.core.models import AuditEvent
from cya.purchasing import registry
from cya.purchasing.models import PurchasingListValue
from cya.purchasing.tests.support import ADDRESS, PurchasingCase
from cya.routing.modules import INVENTORY, VEHICLE_MAINTENANCE
from cya.shell import navigation
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

HOME = "/purchasing/"
CENTERS = f"{HOME}lists/cost-centers/"
PLACES = f"{HOME}lists/locations/"


class Structure(HTMLParser):
    """What a page's marks refer to, read as a browser or a screen reader resolves them."""

    def __init__(self, page):
        super().__init__()
        self.ids, self.labels, self.fields, self.refers, self.headings = [], set(), [], set(), 0
        self.in_label = False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        said = dict(attrs)
        if "id" in said:
            self.ids.append(said["id"])
        for name in ("aria-describedby", "aria-labelledby"):
            self.refers.update((said.get(name) or "").split())
        if tag == "label":
            self.labels.add(said.get("for"))
            self.in_label = True
        elif tag in ("select", "textarea") or (tag == "input" and said.get("type") != "hidden"):
            self.fields.append({**said, "in_label": self.in_label})
        elif tag == "h1":
            self.headings += 1

    def handle_endtag(self, tag):
        if tag == "label":
            self.in_label = False


@override_settings(**real_collaborator_settings())
class ListPageTests(PurchasingCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)
        self.client = self.harness.sign_in("admin")[0]

    def post(self, url, data, form=0):
        """Post as a person does: with the hidden fields the page's form rendered."""
        page = self.client.get(url).content.decode()
        body = [f for f in re.findall(r"<form.*?</form>", page, re.S) if 'name="operation_id"' in f]
        hidden = dict(
            re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', body[form])
        )
        return self.client.post(url, {**hidden, **data})

    def page(self, value_id):
        return reverse("purchasing-value", args=[value_id])

    def test_a_person_adds_changes_retires_and_restores_a_value(self):
        self.assertContains(self.client.get(CENTERS), "This list is optional")
        answer = self.post(f"{CENTERS}new/", {"name": "Training"})
        self.assertRedirects(answer, f"{CENTERS}?saved=1")
        top = str(PurchasingListValue.objects.get().pk)
        self.post(f"{CENTERS}new/", {"name": "<b>Instructors</b>", "parent": top})
        listed = self.client.get(CENTERS)
        self.assertContains(listed, "Training / &lt;b&gt;Instructors&lt;/b&gt;")
        under = str(PurchasingListValue.objects.exclude(pk=top).get().pk)
        page = self.page(under)
        # The parent it has is chosen, and neither itself nor what is under it is offered.
        shown = self.client.get(page)
        self.assertContains(shown, f'<option value="{top}" selected>Training</option>', html=True)
        self.assertNotContains(shown, f'<option value="{under}"')
        answer = self.post(page, {"name": "Teachers", "parent": ""})
        self.assertRedirects(answer, f"{page}?saved=1")
        self.assertRedirects(self.post(page, {}, form=1), f"{page}?saved=1")
        retired = self.client.get(page)
        for words in ("Retired", "Restore it", "Changed", "Added", "Teachers"):
            self.assertContains(retired, words)
        self.assertNotContains(retired, 'name="name"')
        self.assertContains(self.client.get(CENTERS), "cannot be chosen for new ones")
        self.assertRedirects(self.post(page, {}), f"{page}?saved=1")
        self.assertTrue(self.values()[under].active)

    def test_every_page_names_its_fields_and_what_it_refers_to(self):
        value = self.add("LOCATION", "Station 1")
        retired = self.add("LOCATION", "Station 2")
        self.retire(retired)
        pages = [
            self.client.get(url)
            for url in (
                HOME,
                CENTERS,
                PLACES,
                f"{PLACES}new/",
                self.page(value),
                self.page(retired),
            )
        ]
        for field in ("name", "address", "parent"):
            data = {"name": "Station 9", "address": "9 Kept Street", field: " "}
            pages.append(self.post(f"{PLACES}new/", data))
            self.assertContains(pages[-1], 'aria-describedby="form-error"', status_code=400)
        for page in pages:
            with self.subTest(page=page.request["PATH_INFO"], status=page.status_code):
                found = Structure(page.content.decode())
                self.assertEqual(found.headings, 1)
                self.assertEqual(len(found.ids), len(set(found.ids)))
                self.assertLessEqual(found.refers, set(found.ids))
                unnamed = [
                    field
                    for field in found.fields
                    if field.get("id") not in found.labels
                    and "aria-label" not in field
                    and not field["in_label"]
                ]
                self.assertEqual(unnamed, [])

    def test_the_start_page_counts_what_is_in_use(self):
        self.add("COST_CENTER", "Training")
        self.retire(self.add("COST_CENTER", "Old"))
        page = self.client.get(HOME)
        for words in ("Categories", "Cost centers", "Projects", "Purchasing locations"):
            self.assertContains(page, words)
        self.assertRegex(page.content.decode(), r"Cost centers</a></td><td>[^<]+</td><td[^>]*>1<")
        self.assertContains(page, 'aria-label="Purchasing"')

    def test_a_purchasing_location_has_its_address_and_no_storage_without_inventory(self):
        page = self.client.get(f"{PLACES}new/")
        self.assertContains(page, "Delivery address")
        self.assertNotContains(page, "storage_location")
        self.assertNotContains(self.client.get(f"{CENTERS}new/"), "Delivery address")
        answer = self.post(f"{PLACES}new/", {"name": "Station 2", "address": ADDRESS})
        self.assertRedirects(answer, f"{PLACES}?saved=1")
        self.assertContains(self.client.get(PLACES), "Synthetic Station 2<br>12 Example Road")

    def test_a_refused_form_says_why_and_keeps_what_was_typed(self):
        taken = self.add("LOCATION", "Station 1")
        for words, status, change in (
            ("Enter a name", 400, {"name": " "}),
            ("Enter the delivery address", 400, {"address": ""}),
            ("Choose a value from the list", 400, {"parent": "x"}),
            ("no longer exists", 409, {"parent": str(uuid4())}),
            ("already has this name", 409, {"name": "station 1"}),
            ("does not have Inventory", 409, {"storage_location": str(uuid4())}),
            ("Check the form", 400, {"operation_id": "x"}),
        ):
            with self.subTest(change=change):
                data = {"name": "Station 9", "address": "9 Kept Street", "parent": "", **change}
                page = self.post(f"{PLACES}new/", data)
                self.assertContains(page, words, status_code=status)
                self.assertContains(page, "Nothing was changed.", status_code=status)
                if "address" not in change:
                    self.assertContains(page, "9 Kept Street", status_code=status)
        self.assertEqual(list(self.values()), [taken])

    def test_a_page_opened_before_another_change_is_refused(self):
        value = self.add("COST_CENTER", "Training")
        self.change(value, name="Education")
        for data in ({"name": "Teaching", "revision": "1"}, {"stage": "retire", "revision": "1"}):
            with self.subTest(data=data):
                page = self.post(self.page(value), data)
                self.assertContains(page, "Someone else changed this value", status_code=409)
        # Pressing Save again does not overwrite the change: the form keeps its old revision.
        page = self.post(self.page(value), {"name": "Teaching", "revision": "1"})
        self.assertContains(page, 'name="revision" value="1"', status_code=409)
        self.assertEqual(self.values()[value].name, "Education")

    def test_a_form_sent_twice_adds_one_value(self):
        url = f"{CENTERS}new/"
        operation_id = str(uuid4())
        for _ in range(2):
            self.post(url, {"name": "Training", "operation_id": operation_id})
        self.assertEqual(PurchasingListValue.objects.count(), 1)
        page = self.post(url, {"name": "Other", "operation_id": operation_id})
        self.assertEqual(page.status_code, 409)

    def test_an_unknown_list_or_value_is_not_found(self):
        for url in (f"{HOME}lists/ledger/", f"{HOME}lists/ledger/new/", self.page(uuid4())):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def urls(self):
        value = self.add("COST_CENTER", "Training")
        return (HOME, CENTERS, f"{CENTERS}new/", self.page(value))

    def test_a_person_without_the_permission_sees_and_changes_nothing(self):
        """PAZ-5: refused on every page and audited, with no tab."""
        urls = self.urls()
        self.assertEqual(len(urls), len(registry.ROUTES))
        crew = self.harness.sign_in("crew")[0]
        token = crew.cookies["csrftoken"].value
        for url in urls:
            with self.subTest(url=url):
                before = AuditEvent.objects.filter(outcome="DENIED").count()
                self.assertContains(crew.get(url), "", status_code=403)
                self.assertGreater(AuditEvent.objects.filter(outcome="DENIED").count(), before)
                if url not in (HOME, CENTERS):
                    data = {
                        "csrfmiddlewaretoken": token,
                        "operation_id": str(uuid4()),
                        "name": "Forged",
                        "revision": "1",
                    }
                    self.assertEqual(crew.post(url, data).status_code, 403)
        self.assertEqual([value.name for value in self.values().values()], ["Training"])
        self.assertNotContains(crew.get("/"), HOME)
        self.assertContains(self.client.get("/"), HOME)

    def test_a_person_who_is_not_signed_in_is_sent_to_sign_in(self):
        for url in self.urls():
            with self.subTest(url=url):
                answer = Client().get(url)
                self.assertEqual(answer.status_code, 302)
                self.assertIn("/auth/login/", answer["Location"])

    def test_no_page_exists_while_the_agency_lacks_the_module(self):
        """AC-63(2)."""
        urls = self.urls()
        for others in ((INVENTORY,), (INVENTORY, VEHICLE_MAINTENANCE)):
            with self.having(*others):
                for url in urls:
                    with self.subTest(url=url, modules=others):
                        self.assertEqual(self.client.get(url).status_code, 404)
                keys = [tab.key for tab in navigation.module_tabs(self.admin)]
                self.assertNotIn("purchasing", keys)
        self.assertEqual([tab.key for tab in navigation.module_tabs(self.admin)], ["purchasing"])
