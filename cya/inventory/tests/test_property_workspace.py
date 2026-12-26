"""How the property pages lead to each other (issue #795)."""

import re

from django.http import Http404
from django.test import RequestFactory
from django.urls import resolve

from cya.accounts.models import User
from cya.inventory import assignment as assignments
from cya.inventory import recipients
from cya.inventory.assignment_views import assignment_detail, my_property, recipient_property
from cya.inventory.entitlement_views import recipient_entitlements
from cya.inventory.models import Recipient
from cya.inventory.property_search_views import property_search
from cya.inventory.property_views import property_list
from cya.inventory.recipient_views import recipient_detail
from cya.inventory.recovery_views import recovery_detail
from cya.inventory.tests.test_property_assignment import AssignmentCase
from cya.inventory.tests.test_property_recovery import RecoveryMixin
from cya.routing.modules import INVENTORY, test_agency_modules


class PropertyWorkspaceTests(RecoveryMixin, AssignmentCase):
    def open_page(self, view, user=None, data=None, **kwargs):
        request = RequestFactory().get("/inventory/", data or {})
        request.cya_user = user or self.admin
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def follow(self, url, user=None):
        """Open the page a link names, as the same person."""
        path, _mark, query = url.partition("?")
        found = resolve(path)
        data = dict(pair.split("=") for pair in query.split("&")) if query else {}
        return self.open_page(found.func, user, data, **found.kwargs)

    def related(self, page):
        """``{label: address}`` of the links to the other pages about the person."""
        nav = re.search(r'<nav aria-label="More about .*?</nav>', page.content.decode(), re.S)
        return (
            dict(
                (label, url) for url, label in re.findall(r'<a href="([^"]+)">([^<]+)</a>', nav[0])
            )
            if nav
            else {}
        )

    def person_pages(self):
        return {
            "Directory record": (recipient_detail, {"recipient_id": self.person}),
            "What they have": (recipient_property, {"recipient_id": self.person}),
            "What they should have": (recipient_entitlements, {"recipient_id": self.person}),
        }

    def test_each_page_about_a_person_leads_to_the_others(self):
        self.assign(kind="INDEFINITE")
        self.start()
        pages = self.person_pages()
        pages["Property recovery"] = (recovery_detail, {"recovery_id": str(self.open().pk)})
        for label, (view, kwargs) in pages.items():
            with self.subTest(page=label):
                links = self.related(self.open_page(view, **kwargs))
                self.assertEqual(set(links), set(pages) - {label})
                for url in links.values():
                    self.assertEqual(self.follow(url).status_code, 200)

    def test_the_property_link_is_left_out_when_nothing_is_visible(self):
        links = self.related(self.open_page(recipient_detail, recipient_id=self.person))
        self.assertEqual(set(links), {"What they should have"})
        with self.assertRaises(Http404):
            self.open_page(recipient_property, recipient_id=self.person)

    def test_a_viewer_with_property_but_no_directory_access_gets_no_directory_link(self):
        self.assign(kind="INDEFINITE")
        self.allow("property", self.station)
        links = self.related(
            self.open_page(recipient_property, self.supervisor, recipient_id=self.person)
        )
        self.assertEqual(set(links), {"What they should have"})

    def test_a_viewer_with_only_directory_access_gets_no_property_links(self):
        self.assign(kind="INDEFINITE")
        self.start()
        self.allow("directory", None)
        page = self.open_page(recipient_detail, self.supervisor, recipient_id=self.person)
        self.assertEqual(self.related(page), {})

    def test_property_elsewhere_is_not_hinted_at(self):
        self.assign(kind="INDEFINITE")
        self.start()
        self.allow("directory", None)
        self.allow("property", self.other_station)
        page = self.open_page(recipient_detail, self.supervisor, recipient_id=self.person)
        self.assertEqual(set(self.related(page)), {"What they should have"})

    def test_an_inactive_person_still_leads_to_what_they_have(self):
        self.assign(kind="INDEFINITE")
        self.set_active(False)
        page = self.open_page(recipient_detail, recipient_id=self.person)
        links = self.related(page)
        self.assertEqual(self.follow(links["What they have"]).status_code, 200)
        self.assertEqual(self.follow(links["Property recovery"]).status_code, 200)

    def test_search_leads_from_property_to_its_holder_and_back(self):
        assignment_id = self.assign(kind="INDEFINITE")
        name = Recipient.objects.get(pk=self.person).name
        holder = f'<a href="/inventory/recipients/{self.person}/property/">{name}</a>'
        assignment = f"/inventory/assignments/{assignment_id}/"
        for query in (name, self.row(self.asset_id).asset_tag):
            with self.subTest(query=query):
                page = self.open_page(property_search, data={"q": query})
                self.assertContains(page, holder)
                self.assertContains(page, assignment)
        self.assertContains(self.follow(holder.split('"')[1]), assignment)
        self.act(assignments.return_assignment, assignment_id)
        self.assertNotContains(self.open_page(property_search, data={"q": name}), holder)

    def test_a_returned_assignment_does_not_link_to_a_page_that_is_gone(self):
        assignment_id = self.assign(kind="INDEFINITE")
        address = f"/inventory/recipients/{self.person}/property/"
        page = self.open_page(assignment_detail, assignment_id=assignment_id)
        self.assertContains(page, address)
        report = f"/inventory/incidents/new/?assignment={assignment_id}"
        self.assertContains(page, report)
        self.assertEqual(self.follow(report).status_code, 200)
        self.act(assignments.return_assignment, assignment_id)
        page = self.open_page(assignment_detail, assignment_id=assignment_id)
        self.assertNotContains(page, address)
        self.assertNotContains(page, report)

    def test_the_property_page_opens_the_form_that_is_in_use(self):
        opened = re.compile(
            r'<details class="panel property-action" open>\s*<summary[^>]*><h2>([^<]+)'
        )

        def forms(data=None):
            page = self.open_page(property_list, data=data)
            return opened.findall(page.content.decode())

        self.assertEqual(forms(), [])
        self.assertEqual(forms({"recipient": self.person}), ["Assign a quantity"])

    def test_a_person_sees_their_own_property_without_any_grant(self):
        self.assign(kind="INDEFINITE")
        user = User.objects.get(pk=self.supervisor.pk)
        person = Recipient.objects.get(pk=self.person)
        self.invoke(
            recipients.link_recipient_user,
            recipient_id=self.person,
            revision=person.revision,
            user_id=str(user.pk),
        )
        page = self.open_page(my_property, user)
        self.assertContains(page, self.row(self.asset_id).asset_tag)
        self.assertNotContains(page, f"/inventory/recipients/{self.person}/")
