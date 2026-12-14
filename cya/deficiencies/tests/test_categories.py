"""An organization starts with the default deficiency categories (issue #523).

Without a category no deficiency can be reported, so no Failed or Unable check could be recorded.
"""

import importlib
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace

from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from cya.accounts.models import Organization
from cya.core.audit_commands import CommandDenied
from cya.deficiencies.categories import (
    DEFAULT_CATEGORIES,
    default_category_rows,
    ensure_default_categories,
)
from cya.deficiencies.commands import assign_deficiency, report_deficiency
from cya.deficiencies.models import DeficiencyCategory, DeficiencyEvent
from cya.deficiencies.tests.support import DeficiencyCase

MIGRATION = importlib.import_module("cya.deficiencies.migrations.0003_default_categories")
# (label, supply_related, vehicle_related); Vehicle is vehicle-related from SPEC 15.6.0 (#535).
EXPECTED = [
    ("Equipment", False, False),
    ("Supplies / stock", True, False),
    ("Vehicle", False, True),
    ("Other", False, False),
]
# Migration 0003 keeps its own copy, frozen before the vehicle_related flag existed.
MIGRATION_EXPECTED = [(label, supply) for label, supply, _vehicle in EXPECTED]


def categories(organization_id):
    return list(
        DeficiencyCategory.objects.filter(organization_id=organization_id)
        .order_by("label")
        .values_list("label", "supply_related", "vehicle_related", "revision")
    )


def expected_rows():
    return sorted((label, supply, vehicle, 1) for label, supply, vehicle in EXPECTED)


def migration_rows():
    """What 0003 seeds: its frozen copy, with vehicle_related at the column default."""
    return sorted((label, supply, False, 1) for label, supply in MIGRATION_EXPECTED)


class DefaultCategorySeedTests(TransactionTestCase):
    def tearDown(self):
        call_command("flush", verbosity=0, interactive=False, reset_sequences=True)

    def organization(self, name="Sample Agency"):
        return Organization.objects.create(name=name, station_zone="UTC")

    def test_the_owner_chosen_defaults(self):
        self.assertEqual(list(DEFAULT_CATEGORIES), EXPECTED)

    def test_create_organization_starts_with_the_default_categories_once(self):
        call_command(
            "create_organization", name="Sample Agency", time_zone="UTC", stdout=StringIO()
        )
        organization = Organization.objects.get()
        self.assertEqual(categories(organization.pk), expected_rows())
        stable = set(
            DeficiencyCategory.objects.values_list("stable_category_id", flat=True).distinct()
        )
        self.assertEqual(len(stable), 4)
        call_command(
            "create_organization", name="Sample Agency", time_zone="UTC", stdout=StringIO()
        )
        self.assertEqual(DeficiencyCategory.objects.count(), 4)

    def test_seeding_is_idempotent_and_leaves_an_organization_with_any_category_alone(self):
        organization = self.organization()
        now = timezone.now()
        self.assertEqual(ensure_default_categories(organization.pk, now), 4)
        self.assertEqual(ensure_default_categories(organization.pk, now), 0)
        self.assertEqual(categories(organization.pk), expected_rows())

        other = self.organization("Other Agency")
        DeficiencyCategory.objects.create(
            organization=other,
            stable_category_id=default_category_rows(other.pk, now)[0].stable_category_id,
            revision=1,
            label="Hand-made",
            supply_related=False,
            effective_at=now,
        )
        self.assertEqual(ensure_default_categories(other.pk, now), 0)
        self.assertEqual(categories(other.pk), [("Hand-made", False, False, 1)])
        # Seeding one organization never touches another.
        self.assertEqual(categories(organization.pk), expected_rows())

    def test_the_migration_seeds_only_organizations_without_categories(self):
        empty = self.organization()
        seeded = self.organization("Seeded Agency")
        ensure_default_categories(seeded.pk, timezone.now() - timedelta(days=1))
        before = list(DeficiencyCategory.objects.filter(organization=seeded).values())

        editor = SimpleNamespace(connection=connection)
        MIGRATION.seed_default_categories(apps, editor)
        self.assertEqual(categories(empty.pk), migration_rows())
        self.assertEqual(
            list(DeficiencyCategory.objects.filter(organization=seeded).values()), before
        )

        MIGRATION.seed_default_categories(apps, editor)  # a second run changes nothing
        self.assertEqual(DeficiencyCategory.objects.count(), 8)

    def test_the_migration_keeps_its_own_copy_of_the_defaults(self):
        self.assertEqual(list(MIGRATION.DEFAULT_CATEGORIES), MIGRATION_EXPECTED)


class DefaultCategoryUseTests(DeficiencyCase):
    def setUp(self):
        super().setUp()
        # The fixture organization already has synthetic categories; add the defaults beside
        # them, as a new agency would have them, and report through each one.
        DeficiencyCategory.objects.bulk_create(
            default_category_rows(self.org.pk, self.now - timedelta(days=1))
        )
        self.defaults = {
            row.label: row
            for row in DeficiencyCategory.objects.filter(
                organization=self.org, label__in=[label for label, *_ in EXPECTED]
            )
        }

    def report(self, category):
        return report_deficiency(
            vehicle_id=str(self.vehicle.pk),
            target={"item_id": str(self.suction.pk)},
            **self.new_fields(category),
            **self.context(self.crew),
        )

    def assign(self, deficiency_id, actor):
        expected = DeficiencyEvent.objects.filter(deficiency_id=deficiency_id).latest("sequence")
        return assign_deficiency(
            deficiency_id=deficiency_id,
            assignee_id=str(self.supply.pk),
            expected_event_id=str(expected.pk),
            **self.context(actor),
        )

    def test_a_deficiency_can_be_reported_in_each_default_category(self):
        for label, *_ in EXPECTED:
            with self.subTest(category=label):
                self.assertTrue(self.report(self.defaults[label]).body["deficiency_id"])

    def test_a_failed_check_can_create_a_deficiency_in_a_default_category(self):
        result = self.failed(create=self.new_fields(self.defaults["Equipment"]))
        self.assertEqual(len(result.body["deficiency_ids"]), 1)

    def test_only_supplies_lets_a_supply_officer_assign(self):
        for label, supply, _vehicle in EXPECTED:
            deficiency_id = self.report(self.defaults[label]).body["deficiency_id"]
            with self.subTest(category=label):
                if supply:
                    self.assign(deficiency_id, self.supply)
                else:
                    with self.assertRaises(CommandDenied):
                        self.assign(deficiency_id, self.supply)
