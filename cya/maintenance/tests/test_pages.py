"""The permissions page and the first page of each module (SPEC 19.0.0 MAZ-1 to MAZ-4)."""

import re
import uuid
from itertools import combinations

from django.test import override_settings
from django.urls import reverse

from cya.authorization.custom_roles import assign_custom_role
from cya.core.models import AuditEvent
from cya.maintenance import assets
from cya.maintenance.access import module_groups, user_groups
from cya.maintenance.tests.test_grants import BOTH, GrantCase
from cya.routing.catalog import MODULE_KEYS
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE, test_agency_modules
from cya.shell import navigation
from cya.testing.installed import requires_full_install
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings

ACCESS = "/administration/maintenance-access/"
HOMES = {
    VEHICLE_MAINTENANCE: "/vehicle-maintenance/",
    EQUIPMENT_MAINTENANCE: "/equipment-maintenance/",
}


@override_settings(**real_collaborator_settings())
class MaintenancePageTests(GrantCase):
    def setUp(self):
        super().setUp()
        self.harness = RoleHttpHarness(organization=self.org)

    def client_for(self, name):
        return self.harness.sign_in(name)[0]

    def form(self, client, module, role):
        """The fields of one role's form, as the page rendered it."""
        page = client.get(ACCESS).content.decode()
        for form in re.findall(r"<form.*?</form>", page, re.S):
            fields = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form)
            values = {name: [v for n, v in fields if n == name] for name, _value in fields}
            if values.get("module") == [module] and values.get("role") == [role]:
                values["groups"] = re.findall(r'name="groups" value="([^"]+)" checked', form)
                return values
        self.fail(f"no form for {role} in {module}")

    def test_an_administrator_saves_a_role_and_a_resubmitted_form_changes_nothing(self):
        client = self.client_for("admin")
        form = self.form(client, VEHICLE_MAINTENANCE, "SUPERVISOR")
        self.assertEqual(form["groups"], ["view"])
        form["groups"] = ["costs"]
        for _ in range(2):
            self.assertRedirects(client.post(ACCESS, form), f"{ACCESS}?saved=1")
        self.assertEqual(self.groups_of(VEHICLE_MAINTENANCE, "SUPERVISOR"), {"view", "costs"})
        self.assertContains(client.get(f"{ACCESS}?saved=1"), "Permissions saved.")

    def test_refusals_say_why_and_change_nothing(self):
        client = self.client_for("admin")
        form = self.form(client, VEHICLE_MAINTENANCE, "ADMINISTRATOR")
        cases = (
            (409, "At least one active person", {"groups": ["view"]}),
            (409, "already has those permissions", {}),
            (409, "Someone else changed this role", {"current": ["view"], "groups": ["costs"]}),
            (400, "The form was not valid", {"groups": ["everything"]}),
            (400, "The form was not valid", {"module": ["inventory"]}),
            (400, "The form was not valid", {"role": ["OWNER"]}),
            (400, "The form was not valid", {"operation_id": ["x"]}),
        )
        for status, words, change in cases:
            with self.subTest(change=change):
                page = client.post(ACCESS, {**form, **change})
                self.assertContains(page, words, status_code=status)
                self.assertContains(page, "Nothing was changed.", status_code=status)
        self.assertIn("costs", self.groups_of(VEHICLE_MAINTENANCE, "ADMINISTRATOR"))

    def test_the_roles_page_says_why_the_last_full_role_stays(self):
        """MAZ-3: the reason is shown for a Save, a single change and a custom role."""
        words = "nobody else has every maintenance permission"
        every = module_groups(VEHICLE_MAINTENANCE)
        client = self.client_for("admin")
        custom = self.custom_role()
        assign_custom_role(
            custom_role_id=custom, user_id=str(self.supervisor.pk), assigned=True, **self.context()
        )
        # Only the supervisor has every group, first through the built-in role.
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR", *every)
        self.set_groups(VEHICLE_MAINTENANCE, "ADMINISTRATOR", "view")
        self.assertContains(
            self.harness.save(client, self.supervisor, ["CREW"]), words, status_code=409
        )
        self.assertContains(
            self.harness.change(client, self.supervisor, action="REVOKE"), words, status_code=409
        )
        self.set_groups(VEHICLE_MAINTENANCE, custom, *every)
        self.set_groups(VEHICLE_MAINTENANCE, "SUPERVISOR")
        token, _operation_id = self.harness.form(client)
        page = client.post(
            "/administration/roles/",
            {
                "csrfmiddlewaretoken": token,
                "stage": "custom_role",
                "role_action": "RETIRE",
                "role_id": custom,
                "operation_id": str(uuid.uuid4()),
            },
        )
        self.assertContains(page, words, status_code=409)
        self.assertEqual(user_groups(self.supervisor, VEHICLE_MAINTENANCE), set(every))

    def test_the_groups_for_equipment_checks_show(self):
        """MAZ-1: Save shows and sends them like any other group."""
        client = self.client_for("admin")
        opened = client.get(ACCESS)
        self.assertContains(opened, "Check equipment")
        self.assertContains(opened, "Manage checks brings Check equipment with it.")
        form = self.form(client, EQUIPMENT_MAINTENANCE, "CREW")
        self.assertEqual(form["current"], ["check_equipment"])  # its starting grant (MAZ-2)
        form["groups"] = ["manage_checks"]
        self.assertRedirects(client.post(ACCESS, form), f"{ACCESS}?saved=1")
        self.assertEqual(
            self.groups_of(EQUIPMENT_MAINTENANCE, "CREW"), {"check_equipment", "manage_checks"}
        )
        again = self.form(client, VEHICLE_MAINTENANCE, "CREW")
        again["groups"] = ["check_equipment"]
        self.assertContains(client.post(ACCESS, again), "The form was not valid", status_code=400)

    def test_the_shared_check_settings_open_with_equipment_maintenance(self):
        """EQC-17: with only Equipment maintenance, for an Administrator and nobody else."""
        url = reverse("deficiency-configuration")
        only = {EQUIPMENT_MAINTENANCE}
        with test_agency_modules(only), test_agency_modules(only, agency_id=str(self.org.pk)):
            admin, supervisor = self.client_for("admin"), self.client_for("supervisor")
            self.assertEqual(admin.get(url).status_code, 200)
            self.assertEqual(supervisor.get(url).status_code, 403)

    def test_check_equipment_alone_opens_no_maintenance_page(self):
        """MAZ-1, MAZ-5: no rule, work, file or service vendor, and no link that is refused."""
        home = HOMES[EQUIPMENT_MAINTENANCE]
        self.set_groups(EQUIPMENT_MAINTENANCE, "CREW")
        self.assertNotContains(self.client_for("crew").get("/"), home)
        self.set_groups(EQUIPMENT_MAINTENANCE, "CREW", "manage_checks")
        crew = self.client_for("crew")
        for url in (home, f"{home}work/", f"{home}vendors/"):
            with self.subTest(url=url):
                self.assertEqual(crew.get(url).status_code, 403)
        # The one link leads to the list of what to check (EQC-16), beside the problems.
        self.assertNotContains(crew.get("/"), f'href="{home}"')
        self.assertContains(crew.get("/"), f'href="{home}assets/"')
        for url in (f"{home}assets/", f"{home}problems/"):
            self.assertEqual(crew.get(url).status_code, 200)
        self.set_groups(EQUIPMENT_MAINTENANCE, "CREW", "manage_checks", "view")
        self.assertEqual(crew.get(f"{home}vendors/").status_code, 200)
        self.assertContains(crew.get("/"), f'href="{home}"')

    def test_other_roles_are_refused_and_audited(self):
        for name in ("supervisor", "crew"):
            client, user = self.harness.sign_in(name)
            with self.subTest(role=name):
                self.assertEqual(client.get(ACCESS).status_code, 403)
                self.assertEqual(client.post(ACCESS, {}).status_code, 403)
                self.assertTrue(
                    AuditEvent.objects.filter(actor_user=user, outcome="DENIED").exists()
                )
        self.assertNotContains(self.client_for("supervisor").get("/administration/"), ACCESS)
        self.assertContains(self.client_for("admin").get("/administration/"), f'href="{ACCESS}"')

    def test_a_module_page_and_its_link_need_a_permission_of_that_module(self):
        for module, url in HOMES.items():
            with self.subTest(module=module):
                supervisor, crew = self.client_for("supervisor"), self.client_for("crew")
                self.assertEqual(supervisor.get(url).status_code, 200)
                self.assertContains(supervisor.get("/"), f'href="{url}"')
                self.assertNotContains(supervisor.get(url), ACCESS)
                self.assertContains(self.client_for("admin").get(url), ACCESS)
                self.assertEqual(crew.get(url).status_code, 403)
                self.assertNotContains(crew.get("/"), f'href="{url}"')

    def test_equipment_assets_are_reached_from_the_module_and_keep_its_menu(self):
        admin, reader = self.client_for("admin"), self.client_for("supervisor")
        listed, new = "/equipment-maintenance/assets/", "/equipment-maintenance/assets/new/"
        asset_id = assets.create_equipment_asset(
            values={"asset_tag": "EQA-NAV", "name": "Synthetic stretcher"}, **self.context()
        ).body["asset_id"]
        inside = f'<a href="{listed}" aria-current="true">Assets</a>'
        for client in (admin, reader):
            page = client.get("/equipment-maintenance/")
            self.assertContains(page, f'<li><a href="{listed}">Assets</a></li>', html=True)
            self.assertContains(
                page, "Set up templates" if client is admin else "No maintenance rules yet."
            )
            page = client.get(listed)
            self.assertContains(page, f'<a href="{listed}" aria-current="page">Assets</a>')
            self.assertContains(page, "Synthetic stretcher")
            self.assertContains(client.get(f"{listed}{asset_id}/"), inside)
        self.assertContains(admin.get(new), inside)
        self.assertEqual(reader.get(new).status_code, 403)
        self.assertNotContains(reader.get(listed), new)

    def test_home_and_navigation_offer_the_modules_a_person_may_open(self):
        client = self.client_for("supervisor")
        page = client.get("/")
        for title in ("Vehicle maintenance", "Equipment maintenance"):
            self.assertContains(page, f"Open {title}")
        for role in ("SUPERVISOR", "CREW"):  # the supervisor has both
            self.set_groups(EQUIPMENT_MAINTENANCE, role)
        page = client.get("/")
        self.assertNotContains(page, HOMES[EQUIPMENT_MAINTENANCE])
        self.assertContains(page, HOMES[VEHICLE_MAINTENANCE])

    def test_a_full_tab_bar_puts_the_modules_under_more(self):
        every = frozenset(MODULE_KEYS)
        with test_agency_modules(every), test_agency_modules(every, agency_id=str(self.org.pk)):
            nav = navigation.app_navigation(self.admin, "/")
        self.assertEqual(
            [tab["key"] for tab in nav["tabs"]],
            ["home", "inventory", "inspect", "problems", "vehicles"],
        )
        self.assertEqual(
            [(item["label"], item["shortcut"]) for item in nav["more"]][:2],
            [("Equipment", "e"), ("Administration", "a")],
        )

    def navigation_at(self, user, path, modules):
        chosen = frozenset(modules)
        with test_agency_modules(chosen), test_agency_modules(chosen, agency_id=str(self.org.pk)):
            return navigation.app_navigation(user, path)

    @requires_full_install
    def test_vehicles_holds_status_readiness_and_maintenance(self):
        """Issue #895: one Vehicles entry, whose pages follow what each person may open."""
        nav = self.navigation_at(self.admin, "/vehicle-maintenance/work/", MODULE_KEYS)
        self.assertEqual([tab["key"] for tab in nav["tabs"] if tab["current"]], ["vehicles"])
        self.assertEqual(
            [
                (page["label"], page["url"], page["shortcut"], page["current"], page["exact"])
                for page in nav["vehicles"]
            ],
            [
                ("Status", "/status/", None, False, False),
                ("Fleet readiness", "/fleet/readiness/", None, False, False),
                ("Maintenance", "/vehicle-maintenance/", "t", True, False),
            ],
        )
        # The row is only for the pages of Vehicles; the shortcut works everywhere.
        nav = self.navigation_at(self.admin, "/problems/", MODULE_KEYS)
        self.assertEqual(nav["vehicles"], [])
        self.assertEqual(
            nav["inner_places"],
            [{"label": "Vehicle maintenance", "shortcut": "t", "url": "/vehicle-maintenance/"}],
        )
        # Someone without either permission has only Status, so no row and no shortcut.
        nav = self.navigation_at(self.crew, "/status/", MODULE_KEYS)
        self.assertEqual((nav["vehicles"], nav["inner_places"]), ([], []))
        self.assertIn("vehicles", [tab["key"] for tab in nav["tabs"]])

    def test_with_only_vehicle_maintenance_vehicles_opens_it(self):
        nav = self.navigation_at(self.admin, "/vehicle-maintenance/", {VEHICLE_MAINTENANCE})
        [tab] = [tab for tab in nav["tabs"] if tab["key"] == "vehicles"]
        self.assertEqual((tab["url"], tab["current"]), ("/vehicle-maintenance/", True))
        self.assertEqual(nav["vehicles"], [])
        # Crew members start with no permission in the module.
        nav = self.navigation_at(self.crew, "/", {VEHICLE_MAINTENANCE})
        self.assertNotIn("vehicles", [tab["key"] for tab in nav["tabs"]])

    def test_maintenance_has_its_shortcuts_on_every_page(self):
        page = self.client_for("supervisor").get("/")
        for letter, url, name in (
            ("t", HOMES[VEHICLE_MAINTENANCE], "Vehicle maintenance"),
            ("e", HOMES[EQUIPMENT_MAINTENANCE], "Equipment"),
        ):
            self.assertRegex(
                page.content.decode(), rf'href="{url}"[^>]* data-shortcut-go="{letter}"'
            )
            self.assertContains(page, f"Go to {name}")
        page = self.client_for("crew").get("/")
        self.assertNotContains(page, 'data-shortcut-go="t"')

    @requires_full_install
    def test_pages_follow_every_combination_of_modules(self):
        """AC-57(3): the pages of a module the agency lacks answer 404, in every combination."""
        client = self.client_for("admin")
        for size in range(len(MODULE_KEYS) + 1):
            for modules in combinations(MODULE_KEYS, size):
                chosen = frozenset(modules)
                with (
                    self.subTest(modules=modules),
                    test_agency_modules(chosen),
                    test_agency_modules(chosen, agency_id=str(self.org.pk)),
                ):
                    for module, url in HOMES.items():
                        self.assertEqual(
                            client.get(url).status_code, 200 if module in chosen else 404
                        )
                    page = client.get(ACCESS)
                    self.assertEqual(page.status_code, 200 if chosen & BOTH else 404)
                    if chosen & BOTH:
                        for module in BOTH:
                            shown = f'name="module" value="{module}"' in page.content.decode()
                            self.assertEqual(shown, module in chosen)
