"""AC-77, equipment checks across places, modules and people, as a scenario (issue #845)."""

from django.urls import reverse

from cya.authorization.commands import change_role
from cya.authorization.inventory_bootstrap import bootstrap_inventory_access
from cya.checklists.models import Item
from cya.checks.commands import record_check
from cya.checks.conflicts import CheckConflict
from cya.checks.models import CheckRecord
from cya.core.audit_commands import CommandDenied
from cya.core.models import AuditEvent
from cya.deficiencies import closure
from cya.deficiencies.models import Deficiency
from cya.equipment_maintenance import asset_attention, check_alerts, facade
from cya.equipment_maintenance.models import EquipmentCheckAlert
from cya.equipment_maintenance.tests.scenario_base import EquipmentScenario, condition
from cya.inspections.commands import open_or_join_session
from cya.inventory import assignment, recipients
from cya.inventory import property as property_assets
from cya.maintenance import assets
from cya.maintenance.alerts import AlertReport
from cya.notifications.models import NotificationOutbox
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_CHECKS,
)
from cya.testing.agency_case import ids

OUT = "OUT_OF_SERVICE"
ROLES = ("CREW", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "SUPERVISOR", "ADMINISTRATOR")


class AgencyScenario(EquipmentScenario):
    def checked_asset(self, tag, *names, clock=None):
        """An asset with these conditions to check, daily when ``clock`` says from when."""
        asset_id = self.new_asset(tag, f"Synthetic {tag}")
        pins = self.publish_items(asset_id, [condition(name) for name in names or ("Case",)])
        if clock:
            self.plan(asset_id, clock)
        return pins

    # Setup ----------------------------------------------------------------------------------------

    def monitor_and_two_ambulances(self):
        self.ambulances = self.vehicles
        self.pins = self.checked_asset("MONITOR-3", "Power", "Leads", clock="2030-02-01 00:00")
        self.monitor_id = self.pins["Power"]["asset_id"]
        _check, self.problem_id = self.fail_at("2030-02-01 06:30", self.pins["Leads"])
        self.present = Item.objects.create(organization=self.org, label="Monitor present")
        self.vehicle_version = self.published_version([self.spec(self.present)])

    def agencies_by_module_combination(self):
        """One agency whose modules each step names; Inventory has its starting grants."""
        with self.using(INVENTORY):
            bootstrap_inventory_access(str(self.org.pk))
        self.vehicle_problem = self.problem(vehicle=self.vehicles[0])

    def users_of_each_role_with_starting_grants(self):
        self.driver = self.make_user("driver")
        self.grant(self.driver, "VEHICLE_OFFICER")
        change_role(
            target_id=str(self.driver.pk),
            role="CREW",
            action="REVOKE",
            **self.context(self.admin),
        )
        self.people = dict(
            zip(
                ROLES,
                (self.crew, self.officer, self.driver, self.supervisor, self.admin),
                strict=True,
            )
        )

    # Actions --------------------------------------------------------------------------------------

    def check_move_and_check_again(self):
        first, second = self.ambulances
        power = self.pins["Power"]
        self.put_on("2030-02-02 01:00", self.monitor_id, first)
        made = [self.check_at("2030-02-02 06:30", power)]
        self.put_on("2030-02-02 12:00", self.monitor_id, second)
        made.append(self.check_at("2030-02-03 06:30", power))
        # Recorded now, for a move that was made before the last check.
        self.put_on("2030-02-03 12:00", self.monitor_id, first, note="Moved on 2 February")
        self.placed = [row["check_id"] for row in made]
        with self.clock("2030-02-04 06:30"):
            vehicle_id = str(first.pk)
            session_id = open_or_join_session(
                vehicle_id=vehicle_id,
                template_id=str(self.template.pk),
                **self.context(self.crew),
            ).body["session_id"]
            record_check(
                vehicle_id=vehicle_id,
                item_id=str(self.present.pk),
                checklist_version_id=self.vehicle_version,
                outcome="PASSED",
                session_id=session_id,
                **self.context(self.crew),
            )
        self.after_vehicle_check = self.words("2030-02-04 07:30", power, "2030-02-04 07:00")

    def run_equipment_checks_where_module_is_on(self):
        self.runs = {}
        for others in ((), (VEHICLE_CHECKS,), (INVENTORY,)):
            with self.using(EQUIPMENT_MAINTENANCE, *others):
                number = len(self.runs) + 1
                pins = self.checked_asset(f"PUMP-{number}0")
                passed = self.check_at("2030-02-05 07:00", pins["Case"])
                _check, problem_id = self.fail_at("2030-02-05 08:00", pins["Case"])
                self.repair_at("2030-02-05 09:00", problem_id)
                with self.clock("2030-02-05 10:00"):
                    self.verify_problem(problem_id, pins["Case"])
                self.runs[others] = (passed["outcome"], self.status(problem_id))
        with self.using(EQUIPMENT_MAINTENANCE):
            client = self.browser(self.admin)
            self.alone = [
                client.get(url)
                for url in (
                    "/",
                    reverse("equipment-assets"),
                    reverse("equipment-asset", args=[self.monitor_id]),
                    reverse("equipment-maintenance-problems"),
                )
            ]
            self.vehicle_pages_alone = {client.get(url).status_code for url in self.vehicle_urls()}
        with self.using(EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS):
            client = self.browser(self.admin)
            self.vehicle_pages = [client.get(url) for url in self.vehicle_urls()]

    def vehicle_urls(self):
        return (
            reverse("status"),
            reverse("deficiencies"),
            reverse("deficiency-queue"),
        )

    def open_asset_with_inventory_only(self):
        self.owned = self.checked_asset("MONITOR-9")["Case"]
        asset_id = self.owned["asset_id"]
        _check, self.owned_problem = self.fail_at("2030-02-05 07:00", self.owned)
        with self.using(EQUIPMENT_MAINTENANCE, INVENTORY):
            self.in_inventory(asset_id)
        with self.using(INVENTORY):
            client = self.browser(self.admin)
            self.inventory_page = client.get(reverse("inventory-property-asset", args=[asset_id]))
            self.equipment_pages = {
                client.get(url).status_code
                for url in (
                    reverse("equipment-assets"),
                    reverse("equipment-checklist", args=[asset_id]),
                    reverse("equipment-asset-check", args=[asset_id]),
                    reverse("equipment-maintenance-problem", args=[self.owned_problem]),
                )
            }

    def change_status_of_inventory_asset(self):
        asset_id = self.owned["asset_id"]

        def out():
            return self.on_record(
                assets.set_equipment_asset_status,
                "2030-02-05 12:00",
                asset_id,
                status=OUT,
                reason="Synthetic",
            )

        with self.using(EQUIPMENT_MAINTENANCE, INVENTORY):
            self.checked_in_inventory = self.check_at("2030-02-05 11:00", self.owned)["outcome"]
            self.status_refused = self.refusal(out)
            self.status_kept = self.record_of(asset_id).status
        with self.using(EQUIPMENT_MAINTENANCE):
            out()
            self.status_after = self.record_of(asset_id).status

    def tries(self, role):
        """What this person may do of each kind of action, on an asset of their own trial."""
        user = self.people[role]
        pins = self.checked_asset(f"TRIAL-{role}", "Case", "Hose")
        asset_id = pins["Case"]["asset_id"]
        other = self.passes(pins["Hose"], self.partner)["check_id"]
        open_problem = self.report(self.partner, asset_id=asset_id)
        revision = self.record_of(asset_id).revision
        actions = {
            "check": lambda: self.passes(pins["Case"], user),
            "report": lambda: self.report(user, asset_id=asset_id),
            "checklist": lambda: self.save_items(asset_id, [condition("Case")], user=user),
            "schedule": lambda: self.plan(asset_id, "2030-02-01 00:00", user=user),
            "status": lambda: self.run_as(
                user,
                assets.set_equipment_asset_status,
                asset_id=asset_id,
                revision=revision,
                status=OUT,
                reason="Synthetic",
            ),
            "invalidate": lambda: self.invalidate(other, user),
            "close": lambda: self.do(
                closure.close_administrator, open_problem, user, explanation="Synthetic"
            ),
        }
        allowed, audited = set(), True
        for name, act in actions.items():
            denied = AuditEvent.objects.filter(actor_user=user, outcome="DENIED")
            before = denied.count()
            try:
                act()
                allowed.add(name)
            except CommandDenied:
                audited = audited and denied.count() == before + 1
        return allowed, audited

    def direct_request(self, user, name, asset_id, **values):
        """A form that the page did not offer, sent anyway: (status, audited denials)."""
        client = self.browser(user)
        denied = AuditEvent.objects.filter(actor_user=user, outcome="DENIED")
        before = denied.count()
        token = client.cookies["csrftoken"].value
        answer = client.post(
            reverse(name, args=[asset_id]),
            {"csrfmiddlewaretoken": token, "operation_id": ids()["operation_id"], **values},
        )
        return answer.status_code, denied.count() - before

    def try_equipment_actions_by_role(self):
        found = {role: self.tries(role) for role in ROLES}
        self.allowed = {role: allowed for role, (allowed, _audited) in found.items()}
        self.audited = {role: audited for role, (_allowed, audited) in found.items()}
        ending = {
            "checklist_id": self.end_plan(self.monitor_id)["checklist_id"],
            "expected_revision": "1",
            "reason": "Synthetic",
        }
        status = {
            "action": "set_status",
            "revision": self.record_of(self.monitor_id).revision,
            "status": OUT,
            "reason": "Synthetic",
        }
        self.direct = [
            self.direct_request(self.crew, name, self.monitor_id, **values)
            for name, values in (
                ("equipment-checklist-draft-save", {}),
                ("equipment-check-schedule-end", ending),
                ("equipment-asset", status),
            )
        ]
        self.journey = self.crew_journey()
        self.groups("CREW")  # An Administrator takes *check equipment* from Crew.
        with self.using(EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS, INVENTORY):
            self.assign_to_crew(self.owned["asset_id"])
            client = self.browser(self.crew)
            self.crew_home = client.get("/")
            self.crew_pages = {
                client.get(url).status_code
                for url in (
                    reverse("equipment-maintenance"),
                    reverse("equipment-assets"),
                    reverse("equipment-asset", args=[self.monitor_id]),
                    reverse("equipment-asset-check", args=[self.monitor_id]),
                    reverse("equipment-maintenance-problem", args=[self.problem_id]),
                    reverse("equipment-maintenance-check-reports"),
                )
            }
            self.crew_property = client.get(reverse("inventory-my-property"))
        self.groups("CREW", "check_equipment")

    def crew_journey(self):
        """From the menu over the list of equipment to the check, each by the link shown before;
        then pages that no link offers: {page: status}."""
        client = self.browser(self.crew)
        asset = [self.monitor_id]
        steps = (
            ("list", reverse("equipment-assets")),
            ("asset", reverse("equipment-asset", args=asset)),
            ("check", reverse("equipment-asset-check", args=asset)),
        )
        found, page = {}, client.get("/")
        for name, url in steps:
            self.assertContains(page, f'href="{url}"')
            page = client.get(url)
            found[name] = page.status_code
        self.assertContains(page, "Start or join check")
        for name, args in (
            ("equipment-maintenance", []),
            ("equipment-maintenance-asset", asset),
            ("equipment-asset-new", []),
            ("equipment-maintenance-checklist-templates", []),
        ):
            found[name] = client.get(reverse(name, args=args)).status_code
        return found

    def assign_to_crew(self, asset_id):
        self.run_as(
            self.admin,
            property_assets.set_status,
            asset_id=asset_id,
            revision=self.record_of(asset_id).revision,
            status="IN_SERVICE",
            reason="Synthetic",
        )
        person = recipients.create_recipient(
            values={"name": "Synthetic crew member", "kind": "PERSON", "external": False},
            user_id=str(self.crew.pk),
            **self.context(self.admin),
        ).body["recipient_id"]
        assignment.assign(
            asset_id=asset_id,
            revision=self.record_of(asset_id).revision,
            assignee_kind="RECIPIENT",
            assignee_id=person,
            kind="INDEFINITE",
            **self.context(self.admin),
        )

    def repeat_operation_and_check_at_once(self):
        pins = self.checked_asset("BAG-7", "Case", "Hose")
        context = self.context(self.crew)
        once = [self.record(pins["Case"], context=context, outcome="PASSED") for _ in range(2)]
        checks = CheckRecord.all_subjects.filter(asset_id=pins["Case"]["asset_id"])
        self.replayed = (once[0] == once[1], checks.count())
        self.at_one_time = {}
        for name, plan in (("schedule", "2030-02-01 00:00"), ("no schedule", None)):
            pin = self.checked_asset(f"BAG-{name}", clock=plan)["Case"]
            first = self.check_at("2030-02-01 07:00", pin)["check_id"]
            with self.clock("2030-02-01 07:00"):
                with self.assertRaises(CheckConflict) as warned:
                    self.passes(pin, self.partner)
                self.passes(pin, self.partner, acknowledges_check_id=first)
            kept = CheckRecord.all_subjects.filter(asset_id=pin["asset_id"]).count()
            self.at_one_time[name] = (warned.exception.newest["check_id"] == first, kept)

    def end_and_resubscribe_module(self):
        """Off from 11 February at 00:00 to 14 February at 09:00."""
        pin = self.checked_asset("BAG-8", clock="2030-02-10 00:00")["Case"]
        self.check_at("2030-02-10 07:00", pin)
        ended, returned = self.moment("2030-02-11 00:00"), self.moment("2030-02-14 09:00")
        with self.breaks((ended, returned)):
            self.over_break = {
                day: self.words("2030-02-15 07:30", pin, f"2030-02-{day} 07:00")
                for day in (11, 12, 13, 14, 15)
            }
            self.mailed_after_break = self.mail(
                "2030-02-14 09:30", pin["asset_id"], resumed_at=returned
            )

    def mail(self, clock, asset_id, sent_at=None, **values):
        """What the daily email to the Administrator says of the asset when it is sent."""
        with self.clock(clock):
            check_alerts.notify_check_alerts(str(self.org.pk), AlertReport(), **values)
        alerts = EquipmentCheckAlert.objects.filter(
            event__asset_id=asset_id, recipient_user=self.admin
        )
        rows = list(NotificationOutbox.objects.filter(pk__in=alerts.values("outbox_id")))
        with self.clock(sent_at or clock):
            sent = facade.still_visible_many(rows, self.admin)
        return [row.payload["state"] for row in rows if sent[row.pk]]

    def list_and_email_overdue_assets(self):
        names = [f"Item {number}" for number in range(1, 11)]
        left = self.checked_asset("KIT-10", *names, clock="2030-03-01 00:00")
        late = self.checked_asset("KIT-11", clock="2030-03-01 00:00")["Case"]
        for name in names[:3]:
            self.check_at("2030-03-01 07:00", left[name])
        self.asset_state("2030-03-01 08:30", late["asset_id"])  # as the hourly job creates it
        found = asset_attention.attention(self.admin, self.moment("2030-03-01 09:00"))
        self.listed = {
            tag: [row["due"].left for row in found["due_rows"] if pin["asset_id"] in row["url"]]
            for tag, pin in (("KIT-10", left["Item 1"]), ("KIT-11", late))
        }
        first = self.mail("2030-03-01 09:00", left["Item 1"]["asset_id"], "2030-03-01 12:00")
        self.check_at("2030-03-01 11:00", late)  # completed late, before the email is sent
        self.mailed = (first, self.mail("2030-03-01 09:00", late["asset_id"], "2030-03-01 12:00"))

    # Asserts --------------------------------------------------------------------------------------

    def checklist_and_history_follow_asset(self):
        self.assertEqual(set(self.pins_of(self.monitor_id)), {"Power", "Leads"})
        self.assertEqual(self.status(self.problem_id), "OPEN")
        page = self.page("equipment-asset", self.monitor_id)
        self.assertContains(page, "Synthetic problem")
        state = self.asset_state("2030-02-04 05:00", self.monitor_id)
        self.assertEqual((state.has_schedule, state.problems), (True, 1))
        checks = CheckRecord.all_subjects.filter(asset_id=self.monitor_id)
        self.assertEqual(checks.count(), 3)

    def check_keeps_its_place(self):
        rows = CheckRecord.all_subjects.in_bulk(self.placed)
        self.assertEqual(
            [(rows[pk].place_kind, rows[pk].place_vehicle_id) for pk in self.placed],
            [("VEHICLE", vehicle.pk) for vehicle in self.ambulances],
        )

    def asset_and_vehicle_checklists_separate(self):
        self.assertEqual(self.after_vehicle_check, "DUE")
        # The monitor's checks are not the vehicle's: the vehicle has the one check of its own.
        self.assertEqual(
            [str(row.item_id) for row in CheckRecord.objects.all()], [str(self.present.pk)]
        )

    def equipment_checks_need_no_other_module(self):
        self.assertEqual(set(self.runs.values()), {("PASSED", "CLOSED_VERIFIED")})
        self.assertEqual(self.vehicle_pages_alone, {404})
        for page in self.alone:
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, str(self.vehicle_problem.pk))
            self.assertNotContains(page, "Monitor present")
            self.assertNotContains(page, "/problems/queue/")
            words = page.content.decode().split("</style>")[-1]  # without the styles' comments
            self.assertNotIn("Inventory", words)

    def inventory_only_shows_no_equipment_checks(self):
        self.assertEqual(self.equipment_pages, {404})
        self.assertContains(self.inventory_page, "MONITOR-9")
        for words in ("Checklist", "Last fully checked", "Synthetic problem", self.owned_problem):
            self.assertNotContains(self.inventory_page, words)

    def vehicle_figures_exclude_assets(self):
        for page in self.vehicle_pages:
            self.assertEqual(page.status_code, 200)
            for words in ("MONITOR-3", "PUMP-10", self.problem_id):
                self.assertNotContains(page, words)
        self.assertEqual([row.pk for row in Deficiency.objects.all()], [self.vehicle_problem.pk])

    def one_service_status_with_inventory(self):
        self.assertEqual(self.checked_in_inventory, "PASSED")
        self.assertEqual(
            (self.status_refused, self.status_kept, self.status_after),
            ("ASSET_IN_INVENTORY", "IN_SERVICE", OUT),
        )

    def starting_grants_for_equipment_checks(self):
        crew = {"check", "report"}
        manager = crew | {"checklist", "schedule", "status"}
        for role in ROLES[:3]:
            with self.subTest(role=role):
                self.assertEqual(self.allowed[role], crew)
        self.assertEqual(self.allowed["SUPERVISOR"], manager)
        self.assertGreater(self.allowed["ADMINISTRATOR"], manager)
        reached = ("list", "asset", "check")
        self.assertEqual(
            self.journey, {name: 200 if name in reached else 403 for name in self.journey}
        )
        # Without *check equipment*, Crew sees nothing of it, and still their own property.
        self.assertLessEqual(self.crew_pages, {403, 404})
        self.assertNotContains(self.crew_home, "/equipment-maintenance/")
        self.assertContains(self.crew_property, "MONITOR-9")

    def administrator_only_actions_kept(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.assertEqual(
                    self.allowed[role] >= {"invalidate", "close"}, role == "ADMINISTRATOR"
                )
                self.assertEqual(
                    bool(self.allowed[role] & {"invalidate", "close"}), role == "ADMINISTRATOR"
                )

    def refusals_audited(self):
        self.assertEqual(set(self.audited.values()), {True})
        self.assertEqual(self.direct, [(403, 1)] * 3)

    def replay_records_nothing_new(self):
        self.assertEqual(self.replayed, (True, 1))

    def concurrent_checks_warned_and_kept(self):
        self.assertEqual(set(self.at_one_time.values()), {(True, 2)})

    def nothing_owed_while_module_off(self):
        self.assertEqual(self.over_break, {11: None, 12: None, 13: None, 14: None, 15: "DUE"})
        self.assertEqual(self.mailed_after_break, [])

    def one_entry_per_asset_and_due_time(self):
        self.assertEqual(self.listed, {"KIT-10": [7], "KIT-11": [1]})
        self.assertEqual(self.mailed, (["overdue, 7 items left"], []))
