"""Files of contracts, and contracts linked to work (SPEC 19.0.0 PHO-11, MCO-5, MCO-6; #813)."""

import re
from datetime import date, timedelta
from decimal import Decimal

from django.db import DatabaseError, transaction
from django.utils import timezone

from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.maintenance import contract_files as files
from cya.maintenance import contract_links, contracts, work
from cya.maintenance import files as work_files
from cya.maintenance.contracts import CoverChange, TermChange, contract_view
from cya.maintenance.models import (
    MAX_FILES,
    MaintenanceContract,
    MaintenanceContractSubject,
    MaintenanceFile,
)
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.maintenance.tests.test_contracts import SECRET, ContractCase
from cya.maintenance.tests.test_files import FileStore
from cya.maintenance.tests.test_readings import day
from cya.maintenance.work import WorkText
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_CHECKS,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.shell.templatetags.station_time import station_time
from cya.testing.role_http import RoleHttpHarness


class ContractFileCase(FileStore, ContractCase):
    def attach_to(self, contract_id, about="both", *, actor=None, scope=VEHICLE_SCOPE, **values):
        return self.do(
            files.add_contract_file,
            actor=actor or self.both,
            scope=scope,
            contract_id=contract_id,
            about=about,
            **self.uploaded(**values),
        )["file_id"]

    def change(self, command, contract_id, file_id, *, actor=None, scope=VEHICLE_SCOPE, **values):
        return self.do(
            command,
            actor=actor or self.both,
            scope=scope,
            contract_id=contract_id,
            file_id=file_id,
            **values,
        )

    def seen(self, user, scope, contract_id):
        """The ids that are listed; each must open, and nothing else may."""
        listed = {view.id for view in files.contract_files(user, scope, contract_id)}
        for row in MaintenanceFile.objects.filter(contract_id=contract_id):
            opened = files.open_contract_file(user, scope, contract_id, str(row.pk))
            self.assertEqual(opened is not None, str(row.pk) in listed)
        return listed


class FileTests(ContractFileCase):
    def test_a_dual_module_user_can_add_the_first_other_kind_from_this_page(self):
        contract_id = self.create()
        client = RoleHttpHarness(organization=self.org).sign_in("both")[0]

        page = client.get(f"/vehicle-maintenance/contracts/{contract_id}/")
        self.assertContains(page, "Change covered equipment assets and coverage")
        forms = re.findall(r"<form.*?</form>", page.content.decode(), re.S)
        editor = next(form for form in forms if 'name="subject_kind" value="asset"' in form)
        values = dict(re.findall(r'name="([^\"]+)" value="([^\"]*)"', editor))
        values.update(
            {
                "do": "coverage",
                "subject_kind": "asset",
                "subjects": self.asset,
                "coverage": "Annual calibration",
            }
        )

        response = client.post(f"/vehicle-maintenance/contracts/{contract_id}/change/", values)
        self.assertEqual(response.status_code, 302)
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual(view.sections["asset"].subjects[0].id, self.asset)
        self.assertEqual(view.sections["asset"].coverage, "Annual calibration")

    def test_single_module_user_cannot_post_other_kind_coverage(self):
        contract_id = self.create(actor=self.vehicles_only)
        client = RoleHttpHarness(organization=self.org).sign_in("vehicles")[0]
        page = client.get(f"/vehicle-maintenance/contracts/{contract_id}/")
        self.assertNotContains(page, 'name="subject_kind" value="asset"')
        before = MaintenanceContractSubject.objects.filter(contract_id=contract_id).count()

        response = client.post(
            f"/vehicle-maintenance/contracts/{contract_id}/change/",
            {
                "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
                "operation_id": "unused-invalid-kind",
                "do": "coverage",
                "subject_kind": "asset",
                "text_revision": "0",
            },
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            MaintenanceContractSubject.objects.filter(contract_id=contract_id).count(), before
        )

    def test_rendered_invoice_mark_form_posts_its_operation_id(self):
        contract_id = self.create()
        file_id = self.attach_to(contract_id, "vehicle")
        client = RoleHttpHarness(organization=self.org).sign_in("admin")[0]

        page = client.get(f"/vehicle-maintenance/contracts/{contract_id}/")
        self.assertEqual(page.status_code, 200)
        forms = re.findall(r"<form.*?</form>", page.content.decode(), re.S)
        mark_form = next(form for form in forms if 'name="do" value="invoice"' in form)
        operation_id = re.search(r'name="operation_id" value="([^"]+)"', mark_form).group(1)

        response = client.post(
            f"/vehicle-maintenance/contracts/{contract_id}/files/{file_id}/change/",
            {
                "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
                "operation_id": operation_id,
                "do": "invoice",
            },
        )
        self.assertEqual(response.status_code, 302)
        (view,) = files.contract_files(self.admin, VEHICLE_SCOPE, contract_id)
        self.assertTrue(view.invoice)

    def test_a_refused_form_is_open_and_marks_only_its_own_field(self):
        contract_id = self.create()
        client = RoleHttpHarness(organization=self.org).sign_in("both")[0]
        url = f"/vehicle-maintenance/contracts/{contract_id}/"
        page = client.get(url).content.decode()
        self.assertNotIn("<details open>", page)
        forms = re.findall(r"<form.*?</form>", page, re.S)
        for marker, changed, invalid, opened in (
            ('name="do" value="renew"', {"end_on": "2020-01-01"}, "renewal-end", 1),
            ('id="term-start-1"', {"do": "term-save", "end_on": "2020-01-01"}, "term-end-1", 1),
            ('name="subject_kind" value="vehicle"', {"text_revision": "x"}, "", 1),
        ):
            with self.subTest(marker=marker):
                form = next(one for one in forms if marker in one)
                values = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form))
                response = client.post(f"{url}change/", {**values, **changed})
                self.assertEqual(response.status_code, 400)
                shown = response.content.decode()
                self.assertEqual(shown.count("<details open>"), opened)
                marked = re.findall(r'<input id="([^"]+)"[^>]* aria-invalid="true"', shown)
                self.assertEqual(marked, [invalid] if invalid else [])

    def test_a_refused_new_contract_marks_the_field(self):
        client = RoleHttpHarness(organization=self.org).sign_in("both")[0]
        url = "/vehicle-maintenance/contracts/new/"
        form = client.get(url).content.decode()
        values = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form))
        values.update(
            {
                "kind": "WARRANTY",
                "name": "Synthetic plan",
                "vendor": self.vendor_id,
                "start_on": "2026-05-01",
                "end_on": "2026-01-01",
                "vehicle_id": str(self.medic1.pk),
            }
        )
        response = client.post(url, values)
        self.assertEqual(response.status_code, 400)
        marked = re.findall(
            r'<input id="([^"]+)"[^>]* aria-invalid="true"', response.content.decode()
        )
        self.assertEqual(marked, ["contract-end"])
        self.assertFalse(MaintenanceContract.objects.exists())

    def test_times_are_the_agencys_and_the_last_day_is_named(self):
        contract_id = self.create()
        self.attach_to(contract_id, "vehicle")
        client = RoleHttpHarness(organization=self.org).sign_in("both")[0]
        url = f"/vehicle-maintenance/contracts/{contract_id}/"
        (file,) = files.contract_files(self.both, VEHICLE_SCOPE, contract_id)
        self.assertContains(client.get(url), f"added {station_time(file.added_at)} by")
        self.assertContains(client.get(url), "Active, last day Dec. 31, 2026")
        (entry, *_) = contracts.contract_history(self.both, VEHICLE_SCOPE, contract_id)
        self.assertContains(client.get(f"{url}history/"), station_time(entry.at))
        self.assertContains(client.get("/vehicle-maintenance/contracts/"), "last day Dec. 31, 2026")

    def test_an_ended_contract_renders_and_saves_cost_only(self):
        contract_id = self.create()
        self.end(contract_id)
        client = RoleHttpHarness(organization=self.org).sign_in("admin")[0]

        page = client.get(f"/vehicle-maintenance/contracts/{contract_id}/")
        self.assertContains(page, "Save term cost")
        self.assertContains(page, "Its dates cannot change")
        self.assertNotContains(page, "Remove term")
        forms = re.findall(r"<form.*?</form>", page.content.decode(), re.S)
        cost_form = next(form for form in forms if 'value="term-save"' in form)
        values = dict(re.findall(r'name="([^\"]+)" value="([^\"]*)"', cost_form))
        values.update({"do": "term-save", "cost": "925.00"})

        response = client.post(f"/vehicle-maintenance/contracts/{contract_id}/change/", values)
        self.assertEqual(response.status_code, 302)
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual(view.terms[0].cost, Decimal("925.00"))

    def test_a_file_is_known_only_where_it_is_about(self):
        """AC-62(1): also by a direct request."""
        contract_id = self.create()
        self.share(contract_id)
        about = {one: self.attach_to(contract_id, one) for one in files.ABOUT}
        self.assertEqual(
            self.seen(self.vehicles_only, VEHICLE_SCOPE, contract_id), {about["vehicle"]}
        )
        self.assertEqual(self.seen(self.assets_only, ASSET_SCOPE, contract_id), {about["asset"]})
        self.assertEqual(self.seen(self.both, ASSET_SCOPE, contract_id), set(about.values()))
        self.assertEqual(self.seen(self.viewer, VEHICLE_SCOPE, contract_id), set())
        self.assertEqual(self.seen(self.vehicles_only, ASSET_SCOPE, contract_id), set())
        only = {VEHICLE_CHECKS, VEHICLE_MAINTENANCE}
        with test_agency_modules(only, agency_id=str(self.org.pk)), test_agency_modules(only):
            self.assertEqual(self.seen(self.both, VEHICLE_SCOPE, contract_id), {about["vehicle"]})
        # Neither is it a file of work.
        self.assertIsNone(work_files.file_state(str(self.org.pk), about["vehicle"]))

    def test_a_file_about_both_is_withheld_from_when_the_contract_is_shared(self):
        contract_id = self.create()
        early = self.attach_to(contract_id)
        gone = self.attach_to(contract_id)
        self.change(files.remove_contract_file, contract_id, gone, reason="Wrong one")
        self.assertEqual(self.seen(self.vehicles_only, VEHICLE_SCOPE, contract_id), {early, gone})
        self.share(contract_id)
        self.assertEqual(self.seen(self.vehicles_only, VEHICLE_SCOPE, contract_id), set())
        # Afterwards the one that was removed before the contract was shared is known again.
        self.cover(contract_id, CoverChange("asset", remove=(self.asset,)))
        self.assertEqual(self.seen(self.vehicles_only, VEHICLE_SCOPE, contract_id), {gone})
        late = self.attach_to(contract_id)
        self.assertEqual(self.seen(self.vehicles_only, VEHICLE_SCOPE, contract_id), {gone, late})

    def test_an_invoice_of_a_shared_contract_needs_costs_in_both_modules(self):
        contract_id = self.create()
        invoice = self.attach_to(contract_id, "vehicle", invoice=True)
        self.assertEqual(self.seen(self.vehicles_only, VEHICLE_SCOPE, contract_id), {invoice})
        self.assertEqual(self.seen(self.no_costs, VEHICLE_SCOPE, contract_id), set())
        self.share(contract_id)
        for user in (self.vehicles_only, self.no_costs):
            self.assertEqual(self.seen(user, VEHICLE_SCOPE, contract_id), set())
            with self.assertRaises(contracts.ContractRefused) as caught:
                self.change(
                    files.mark_contract_file, contract_id, invoice, actor=user, invoice=False
                )
            self.assertEqual(caught.exception.reason_code, "FILE_NOT_FOUND")
        self.change(files.mark_contract_file, contract_id, invoice, invoice=False)
        self.assertEqual(self.seen(self.no_costs, VEHICLE_SCOPE, contract_id), {invoice})

    def test_whoever_added_an_invoice_may_take_it_off_without_opening_it(self):
        contract_id = self.create()
        mine = self.attach_to(contract_id, "vehicle", actor=self.no_costs, invoice=True)
        (view,) = files.contract_files(self.no_costs, VEHICLE_SCOPE, contract_id)
        self.assertEqual((view.id, view.can), (mine, {"remove"}))
        self.assertIsNone(files.open_contract_file(self.no_costs, VEHICLE_SCOPE, contract_id, mine))
        self.change(
            files.remove_contract_file, contract_id, mine, actor=self.no_costs, reason="Mistake"
        )

    def test_a_file_is_added_and_removed_by_someone_with_each_module_it_is_about(self):
        contract_id = self.create()
        self.share(contract_id)
        for about in ("asset", "both"):
            with self.assertRaises(CommandDenied):
                self.attach_to(contract_id, about, actor=self.vehicles_only)
        own = self.attach_to(contract_id, "vehicle", actor=self.vehicles_only)
        hidden = self.attach_to(contract_id, "both")
        for user, file_id in ((self.vehicles_only, hidden), (self.assets_only, own)):
            scope = VEHICLE_SCOPE if user is self.vehicles_only else ASSET_SCOPE
            self.refused(
                "FILE_NOT_FOUND",
                files.remove_contract_file,
                actor=user,
                scope=scope,
                contract_id=contract_id,
                file_id=file_id,
                reason="no",
            )
        self.change(files.remove_contract_file, contract_id, own, reason=SECRET)
        self.refused(
            "FILE_REMOVED",
            files.remove_contract_file,
            actor=self.both,
            scope=VEHICLE_SCOPE,
            contract_id=contract_id,
            file_id=own,
            reason="again",
        )
        with self.assertRaises(CommandDenied):
            self.change(files.purge_contract_file, contract_id, own, reason="Private")
        self.change(files.purge_contract_file, contract_id, own, actor=self.admin, reason="Private")
        events = AuditEvent.objects.filter(organization=self.org).values_list("new_snapshot")
        self.assertNotIn(SECRET, str(list(events)))

    def test_ten_files_and_none_after_the_end(self):
        contract_id = self.create()
        for _number in range(MAX_FILES):
            last = self.attach_to(contract_id, "vehicle")
        for code in ("FILE_LIMIT_REACHED", "CONTRACT_ENDED"):
            with self.assertRaises(contracts.ContractRefused) as caught:
                self.attach_to(contract_id, "vehicle")
            self.assertEqual(caught.exception.reason_code, code)
            if code == "FILE_LIMIT_REACHED":
                self.change(files.remove_contract_file, contract_id, last, reason="Room")
                self.attach_to(contract_id, "vehicle")
                self.end(contract_id)
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual(files.may_add_about(self.both, view), ())

    def test_a_file_is_about_what_the_contract_covers(self):
        contract_id = self.create()
        with self.assertRaises(contracts.ContractRefused):
            self.attach_to(contract_id, "asset")
        view = contract_view(self.both, VEHICLE_SCOPE, contract_id)
        self.assertEqual(files.may_add_about(self.both, view), ("both", "vehicle"))
        view = contract_view(self.vehicles_only, VEHICLE_SCOPE, contract_id)
        self.assertEqual(files.may_add_about(self.vehicles_only, view), ("vehicle",))

    def test_the_server_keeps_a_copy_until_thirty_days_after_the_last_term(self):
        """PHO-11."""
        term = TermChange(date(2026, 1, 1), date(2026, 3, 31))
        contract_id = self.create(terms=(term,))
        open_ended = self.create(terms=(TermChange(date(2026, 1, 1)),))
        ended = self.create()
        kept = {one: self.attach_to(one) for one in (contract_id, open_ended, ended)}
        self.end(ended)
        ended_at = MaintenanceContract.objects.get(pk=ended).recorded_at
        organization_id = str(self.org.pk)

        def split(now):
            """What the jobs keep; for each file the three questions must agree."""
            retained = work_files.FILES.retained_files(organization_id, now)
            expired = work_files.FILES.expired_files(organization_id, now)
            found = {str(row.pk) for row in retained}
            self.assertEqual(found | {str(row.pk) for row in expired}, set(kept.values()))
            self.assertFalse(found & {str(row.pk) for row in expired})
            for one, file_id in kept.items():
                owner = MaintenanceContract.objects.get(pk=one)
                self.assertEqual(work_files.FILES.retained(owner, now), file_id in found)
            return found

        self.assertEqual(split(timezone.now()), set(kept.values()))
        self.assertEqual(
            split(ended_at + timedelta(days=33)), {kept[contract_id], kept[open_ended]}
        )
        self.assertEqual(split(day(4, 30)), {kept[contract_id], kept[open_ended]})
        self.assertEqual(split(day(5, 3)), {kept[open_ended]})
        self.terms(contract_id, TermChange(date(2026, 5, 1), date(2026, 12, 31)))
        self.assertEqual(split(day(5, 3)), {kept[contract_id], kept[open_ended]})

    def test_the_database_keeps_one_owner_and_what_the_file_is_about(self):
        contract_id = self.create()
        row = MaintenanceFile.objects.get(pk=self.attach_to(contract_id))
        for changed in ({"about": ""}, {"about": "vehicles"}, {"contract_id": None}):
            with self.subTest(changed), self.assertRaises(DatabaseError), transaction.atomic():
                MaintenanceFile.objects.filter(pk=row.pk).update(**changed)


class LinkTests(ContractCase):
    def posted(self, vehicle=None):
        return self.do(
            work.post_work,
            vehicle_id=str((vehicle or self.medic1).pk),
            text=WorkText("REPAIR", day(1, 5), "Synthetic repair", "Us"),
        )["work_id"]

    def linking(self, command, work_id, contract_id, actor):
        return self.do(
            command, actor=actor, scope=VEHICLE_SCOPE, work_id=work_id, contract_id=contract_id
        )

    def test_a_contract_in_force_is_linked_and_unlinked(self):
        """MCO-5."""
        contract_id, work_id = self.create(), self.posted()
        self.set_groups(VEHICLE_MAINTENANCE, "VEHICLE_OFFICER", "view", "record_work", "contracts")
        self.linking(contract_links.link_contract, work_id, contract_id, self.officer)
        linked = contract_links.contracts_of_work(self.officer, VEHICLE_SCOPE, work_id)
        self.assertEqual([view.id for view in linked], [contract_id])
        # Someone without contracts is told of none.
        self.assertEqual(contract_links.contracts_of_work(self.viewer, VEHICLE_SCOPE, work_id), ())
        with self.assertRaises(contracts.ContractRefused) as caught:
            self.linking(contract_links.link_contract, work_id, contract_id, self.officer)
        self.assertEqual(caught.exception.reason_code, "NO_CHANGE")
        self.linking(contract_links.unlink_contract, work_id, contract_id, self.officer)
        self.assertEqual(contract_links.contracts_of_work(self.officer, VEHICLE_SCOPE, work_id), ())
        self.linking(contract_links.link_contract, work_id, contract_id, self.officer)

    def test_a_link_needs_both_groups_and_a_contract_in_force_for_that_subject(self):
        contract_id, work_id = self.create(), self.posted()
        later = self.create(terms=(TermChange(date(2026, 1, 6)),))
        # An officer records work but has no contracts: it is as if there were none.
        for actor, target, code in (
            (self.officer, contract_id, "CONTRACT_NOT_FOUND"),
            (self.admin, later, "CONTRACT_NOT_FOUND"),
        ):
            with self.assertRaises(contracts.ContractRefused) as caught:
                self.linking(contract_links.link_contract, work_id, target, actor)
            self.assertEqual(caught.exception.reason_code, code)
        with self.assertRaises(contracts.ContractRefused):
            self.linking(
                contract_links.link_contract, self.posted(self.medic2), contract_id, self.admin
            )
        with self.assertRaises(CommandDenied):
            self.linking(contract_links.link_contract, work_id, contract_id, self.vehicles_only)


class OneModuleTests(ContractFileCase):
    def test_contracts_work_with_either_maintenance_module_alone(self):
        """The agency has one module: neither the other one, Inventory nor Vehicle checks."""
        cases = (
            (VEHICLE_MAINTENANCE, "vehicle", str(self.medic1.pk), "vehicles"),
            (EQUIPMENT_MAINTENANCE, "asset", self.asset, "assets"),
        )
        homes = {
            VEHICLE_MAINTENANCE: "/vehicle-maintenance/",
            EQUIPMENT_MAINTENANCE: "/equipment-maintenance/",
        }
        clients = {
            name: RoleHttpHarness(organization=self.org).sign_in(name)[0]
            for name in ("vehicles", "assets")
        }
        for module, kind, subject_id, name in cases:
            client, home = clients[name], homes[module]
            other = next(url for key, url in homes.items() if key != module)
            with (
                self.subTest(module=module),
                test_agency_modules({module}, agency_id=str(self.org.pk)),
                test_agency_modules({module}),
            ):
                page = client.get(f"{home}contracts/new/")
                self.assertEqual(page.status_code, 200)
                form = re.findall(r"<form.*?</form>", page.content.decode(), re.S)[-1]
                values = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form))
                values.update(
                    {
                        "kind": "WARRANTY",
                        "name": f"Synthetic {kind} warranty",
                        "vendor": self.vendor_id,
                        "start_on": "2026-01-01",
                        "end_on": "2026-12-31",
                        "cost": "12.50",
                        f"{kind}_id": subject_id,
                        f"{kind}_coverage": "Synthetic words",
                    }
                )
                saved = client.post(f"{home}contracts/new/", values)
                self.assertEqual(saved.status_code, 302)
                url = saved["Location"].partition("?")[0]
                for path in (
                    url,
                    f"{url}history/",
                    f"{home}contracts/",
                    f"{home}reports/?report=contracts&run=1",
                ):
                    self.assertContains(client.get(path), f"Synthetic {kind} warranty")
                self.assertContains(client.get(url), "12.5")
                for path in (url.replace(home, other), f"{other}contracts/"):
                    self.assertEqual(client.get(path).status_code, 404)
