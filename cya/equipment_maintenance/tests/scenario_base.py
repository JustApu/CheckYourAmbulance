"""What the scenarios of equipment checks share (SPEC §23 AC-74 to AC-77, issue #845).

A scenario is a class with one method for each step of the catalog, run in the catalog's order by
``cya.equipment_maintenance.scenario_steps``. The actions keep what they saw and the asserts check
it. Everything goes through the audited commands and the pages; only the clock is set.
"""

from contextlib import contextmanager
from datetime import date, datetime, time
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from cya.checks import asset_checks
from cya.checks.models import CheckRecord
from cya.core import admin_pages
from cya.core.audit_commands import CommandRefused
from cya.deficiencies import commands
from cya.deficiencies.models import DeficiencyEvidence
from cya.equipment_maintenance import (
    asset_states,
    checklist_commands,
    checklist_copies,
    schedules,
)
from cya.equipment_maintenance.models import (
    EquipmentChecklistDraft,
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
)
from cya.inventory import catalog, conditions
from cya.inventory.commands import create_location
from cya.maintenance import assets
from cya.maintenance.tests.test_asset_obligation_commands import AssetOwedCase
from cya.obligations import asset_due, asset_obligations, module_breaks
from cya.routing.modules import test_agency_modules
from cya.testing.equipment_checks import confirm
from cya.testing.forms import form_with, link_called, press
from cya.testing.role_http import RoleHttpHarness, real_collaborator_settings


def condition(name):
    return {"name": name, "kind": "condition"}


def count(name, expected, unit):
    return {"name": name, "kind": "count", "expected_count": expected, "unit": unit}


def measurement(name, unit, minimum="", maximum=""):
    return {
        "name": name,
        "kind": "measurement",
        "unit": unit,
        "minimum": minimum,
        "maximum": maximum,
    }


def expiration(name):
    return {"name": name, "kind": "expiration_date"}


class EquipmentScenario(AssetOwedCase):
    """The agency of the asset tests: an administrator, a supervisor, two crew members, two
    vehicles and the monitor with its items Power and Leads. Day 0 is tomorrow, in UTC."""

    def setUp(self):
        super().setUp()
        settings = override_settings(**real_collaborator_settings())
        settings.enable()
        self.addCleanup(settings.disable)
        self.harness = RoleHttpHarness(organization=self.org)

    # The clock ------------------------------------------------------------------------------------

    zone = "UTC"  # of the agency's station; a step that moves the station changes it

    def moment(self, text):
        """``2030-04-01 08:00`` at the station."""
        return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(self.zone))

    def clock(self, text):
        return patch("django.utils.timezone.now", return_value=self.moment(text))

    # Setup ----------------------------------------------------------------------------------------

    def run_as(self, user, command, **values):
        return confirm(command, user=user, **values, **admin_pages.context_ids(user))

    def new_asset(self, tag, name, **values):
        return self.run_as(
            self.admin,
            assets.create_equipment_asset,
            values={"asset_tag": tag, "name": name, **values},
        ).body["asset_id"]

    def save_items(self, asset_id, items, *, user=None):
        """Save the asset's next draft; an item of the checklist in use keeps its identity by its
        name, or by ``was``, its name until now."""
        opened = EquipmentChecklistOpen.objects.filter(asset_id=asset_id).first()
        source = opened and self.version(asset_id)
        known = {row.name: str(row.item_id) for row in self.version_items(source)} if source else {}
        draft = EquipmentChecklistDraft.objects.filter(asset_id=asset_id).first()
        rows = []
        for item in items:
            item = dict(item)
            identity = known.get(item.pop("was", item["name"]))
            rows.append(
                {**item, "item_id": identity}
                if identity
                else {**item, "draft_item_id": str(uuid4())}
            )
        return self.run_as(
            user or self.admin,
            checklist_commands.save_checklist_draft,
            asset_id=asset_id,
            checklist_id=str(opened.checklist_id) if opened else None,
            source_version_id=str(source.pk) if source else None,
            expected_draft_id=str(draft.pk) if draft else None,
            expected_revision=draft.revision if draft else 0,
            items=rows,
        )

    def publish_items(self, asset_id, items=None, *, user=None):
        """Publish these items, or the draft that is there: {item name: its pin for a check}."""
        if items is not None:
            self.save_items(asset_id, items, user=user)
        draft = EquipmentChecklistDraft.objects.get(asset_id=asset_id)
        self.run_as(
            user or self.admin,
            checklist_commands.publish_checklist_draft,
            asset_id=asset_id,
            expected_draft_id=str(draft.pk),
            expected_revision=draft.revision,
        )
        return self.pins_of(asset_id)

    def set_up_on_page(self, asset_id, items, user):
        """Type these items into the checklist's page, one for each save, and publish them there:
        {item name: its pin for a check}."""
        client = self.browser(user)
        page = client.get(reverse("equipment-checklist", args=[asset_id]))
        for item in items:
            form = form_with(page, "Save draft")
            for name, value in item.items():
                form.type_in("item_name" if name == "name" else name, value, nth=-1)
            page = press(client, page, form)
            self.assertContains(page, "Draft saved.")
            self.assertContains(page, "data-focus-on-load>")
        page = press(client, page, form_with(page, "Publish version"))
        self.assertContains(page, "Checklist version published.")
        return self.pins_of(asset_id)

    def discard(self, asset_id):
        draft = EquipmentChecklistDraft.objects.get(asset_id=asset_id)
        self.run_as(
            self.admin,
            checklist_commands.discard_checklist_draft,
            asset_id=asset_id,
            expected_draft_id=str(draft.pk),
            expected_revision=draft.revision,
        )

    @staticmethod
    def started(asset_ids):
        """Those of these assets that have a checklist in use."""
        opened = EquipmentChecklistOpen.objects.filter(asset_id__in=asset_ids)
        return {str(row.asset_id) for row in opened}

    def version(self, asset_id):
        return (
            EquipmentChecklistVersion.objects.filter(asset_id=asset_id)
            .order_by("-revision")
            .first()
        )

    @staticmethod
    def version_items(version):
        rows = EquipmentChecklistVersionItem.objects.filter(version_id=version.pk)
        return list(rows.order_by("position"))

    def pins_of(self, asset_id):
        version = self.version(asset_id)
        return {
            row.name: self.pin(asset_id, row.item_id, str(version.pk))
            for row in self.version_items(version)
        }

    def items_of(self, asset_id):
        """What the items of the newest version say, in order, without their identities."""
        return [
            checklist_copies.item_values(row) for row in self.version_items(self.version(asset_id))
        ]

    def plan(self, asset_id, clock, *, revision=0, first="", due="07:00", user=None, **values):
        """Set the asset's schedule at that moment: every day, an hour each side, or as named."""
        checklist_id = str(EquipmentChecklistOpen.objects.get(asset_id=asset_id).checklist_id)
        with self.clock(clock):
            return self.run_as(
                user or self.admin,
                schedules.set_check_schedule,
                **{
                    "asset_id": asset_id,
                    "checklist_id": checklist_id,
                    "expected_revision": revision,
                    "repeat": "daily",
                    "first_date": date.fromisoformat(first or clock[:10]),
                    "due_time": time.fromisoformat(due),
                    "window_seconds": 3600,
                    "grace_seconds": 3600,
                    **values,
                },
            )

    def end_plan(self, asset_id, revision=1, **values):
        """The arguments of the command that ends the asset's schedule."""
        opened = EquipmentChecklistOpen.objects.get(asset_id=asset_id)
        return {
            "asset_id": asset_id,
            "checklist_id": str(opened.checklist_id),
            "expected_revision": revision,
            "reason": "Synthetic",
            **values,
        }

    @contextmanager
    def using(self, *modules):
        with (
            test_agency_modules(set(modules), agency_id=str(self.org.pk)),
            test_agency_modules(set(modules)),
        ):
            yield

    # The equipment record -------------------------------------------------------------------------

    def record_of(self, asset_id):
        return assets.asset_contexts(self.admin, [asset_id])[asset_id]

    def on_record(self, command, clock, asset_id, *, user=None, **values):
        """Move the asset, or change its service status, at that moment."""
        revision = self.record_of(asset_id).revision
        with self.clock(clock):
            return self.run_as(
                user or self.supervisor, command, asset_id=asset_id, revision=revision, **values
            ).body

    def put_on(self, clock, asset_id, vehicle, **values):
        self.on_record(
            assets.move_equipment_asset,
            clock,
            asset_id,
            user=self.admin,
            place_kind="VEHICLE",
            vehicle_id=str(vehicle.pk),
            **values,
        )

    def in_inventory(self, asset_id):
        """Give the asset an item and a home in Inventory, with that module on."""
        item_id = catalog.create_item(
            values={
                "internal_id": "MON-1",
                "name": "Synthetic cardiac monitor",
                "base_unit": "each",
                "kind": "INVENTORY",
                "tracking_mode": "INDIVIDUAL",
                "lot_policy": "NOT_TRACKED",
                "expiry_policy": "NOT_TRACKED",
            },
            **self.context(self.admin),
        ).body["item_id"]
        self.station = create_location(
            name="Synthetic station 1", kind="ORDINARY", **self.context(self.admin)
        ).body["location_id"]
        conditions.ensure_default_conditions(self.org.pk)
        self.run_as(
            self.admin,
            assets.add_asset_to_inventory,
            asset_id=asset_id,
            revision=self.record_of(asset_id).revision,
            item_id=item_id,
            home_location_id=self.station,
        )

    @staticmethod
    def breaks(*periods):
        """The agency did not have the module in these periods."""
        return patch.object(module_breaks, "current_breaks", return_value=periods)

    # What is owed ---------------------------------------------------------------------------------

    def check_at(self, clock, pin, *, outcome="PASSED", **values):
        with self.clock(clock):
            asset_obligations.reconcile_asset(self.org.pk, pin["asset_id"])
            newest = asset_checks.newest_checks(self.org.pk, pin["asset_id"])
            shown = newest.get(pin["asset_item_id"])  # as the page shows it
            values.setdefault("basis_check_id", shown and str(shown.pk))
            return self.record(pin, outcome=outcome, **values)

    def fail_at(self, clock, pin, *, severity="CRITICAL", **values):
        """A Failed check with a new problem of its own: (check id, problem id)."""
        problem = {"create": {**self.new_problem()["create"], "severity": severity}}
        made = self.check_at(clock, pin, outcome="FAILED", deficiency=problem, **values)
        return made["check_id"], str(self.problem_of(made["check_id"]))

    @staticmethod
    def problem_of(check_id):
        [evidence] = DeficiencyEvidence.objects.filter(check_record_id=check_id)
        return evidence.deficiency_id

    def repair_at(self, clock, problem_id):
        with self.clock(clock):
            self.do(commands.assign_deficiency, problem_id, assignee_id=str(self.crew.pk))
            self.do(commands.start_work, problem_id)
            self.do(commands.record_correction, problem_id, self.crew)

    def verify_on_page(self, clock, problem_id, user=None, **values):
        """Follow *Check the repair* from the problem's page and save a Pass for the one item that
        it waits for: the check's id."""
        with self.clock(clock):
            client = self.browser(user or self.crew)
            page = client.get(reverse("equipment-maintenance-problem", args=[problem_id]))
            page = client.get(link_called(page, "Check the repair"))
            form = form_with(page, "Save result")
            for name, value in {"outcome": "PASSED", **values}.items():
                form.type_in(name, value)
            page = press(client, page, form)
            self.assertContains(page, "Check saved.")
        check = CheckRecord.all_subjects.get(verification_for_deficiency_id=problem_id)
        return str(check.pk)

    def owed_at(self, clock, pin, due):
        """The state, at that moment, of what the item owes for that due time; None is nothing."""
        with self.clock(clock):
            asset_obligations.reconcile_asset(self.org.pk, pin["asset_id"])
        found = asset_due.due_times(
            self.org.pk,
            pin["asset_id"],
            self.moment(clock),
            since=self.moment(due),
            until=self.moment(due),
        )
        states = [each.states.get(pin["asset_item_id"]) for each in found]
        return states[0] if states else None

    def words(self, clock, pin, due):
        found = self.owed_at(clock, pin, due)
        return found and str(found.state)

    def asset_state(self, clock, asset_id):
        """What the list of equipment says of the asset at that moment."""
        with self.clock(clock):
            asset_obligations.reconcile_asset(self.org.pk, asset_id)
            subjects = assets.asset_subjects(str(self.org.pk), [asset_id])
            return asset_states.asset_states(str(self.org.pk), subjects, self.moment(clock))[
                asset_id
            ]

    # Checklists -----------------------------------------------------------------------------------

    def copy_from(self, source, target):
        found = checklist_copies.source_of(str(self.org.pk), source, timezone.now())
        self.run_as(
            self.admin,
            checklist_copies.copy_checklist,
            asset_id=target,
            source_asset_id=source,
            source_version_id=str(found[1].pk),
        )

    def refusal(self, call, error=CommandRefused):
        """The code that this change is refused with."""
        with self.assertRaises(error) as caught:
            call()
        return getattr(caught.exception, "reason_code", None) or caught.exception.code

    def browser(self, user):
        return self.harness.sign_in(user.idp_subject)[0]

    def page(self, name, *args, user=None, query=None):
        return self.browser(user or self.admin).get(reverse(name, args=args), query or {})
