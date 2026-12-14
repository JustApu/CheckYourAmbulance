"""Deficiency categories: the defaults an organization starts with (issue #523).

Categories are data (deficiency_category, a V table), and reporting a deficiency needs one, so an
organization without any could not record a Failed or Unable check (DEFICIENCY_REQUIRED). The
owner chose the starting set on 2026-12-11. `supply_related` is the flag SPEC §3.3 reads for a
Supply Officer's right to assign and work a deficiency (PERM-07); `vehicle_related` is the same
for a Vehicle Officer (SPEC 15.6.0, issue #535), and the owner marked "Vehicle" on 2026-12-13. Administrator configuration of
categories is issue #11; this module only seeds the defaults.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.deficiencies.models import DeficiencyCategory

# (label, supply_related, vehicle_related). A reporter is offered categories sorted by label (report_options).
DEFAULT_CATEGORIES = (
    ("Equipment", False, False),
    ("Supplies / stock", True, False),
    ("Vehicle", False, True),
    ("Other", False, False),
)


def default_category_rows(organization_id, effective_at):
    """The first revisions of the default categories, each under a new stable id (unsaved)."""
    return [
        DeficiencyCategory(
            organization_id=organization_id,
            stable_category_id=new_id(),
            revision=1,
            label=label,
            supply_related=supply_related,
            vehicle_related=vehicle_related,
            effective_at=effective_at,
        )
        for label, supply_related, vehicle_related in DEFAULT_CATEGORIES
    ]


def ensure_default_categories(organization_id, effective_at):
    """Insert the default categories when the organization has none; returns how many.

    Idempotent and never overwrites: an organization with any category revision, default or
    not, is left alone. The organization row is locked first, so two callers cannot both see
    "none" and seed twice.
    """
    with transaction.atomic():
        Organization.objects.select_for_update().filter(pk=organization_id).exists()
        if DeficiencyCategory.objects.filter(organization_id=organization_id).exists():
            return 0
        rows = default_category_rows(organization_id, effective_at)
        DeficiencyCategory.objects.bulk_create(rows)
    return len(rows)
