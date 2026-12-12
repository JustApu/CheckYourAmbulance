"""Give an existing organization with no deficiency categories the defaults (issue #523).

Provisioning and create_organization seed the default categories from now on
(cya.deficiencies.categories). An organization created before that has none, and reporting a
deficiency needs one, so no Failed or Unable check could be recorded there. This inserts the same
four first revisions, effective at the migration instant, for each organization in the database
that has no category revision at all. An organization with any category is left alone, so
running it where categories were inserted by hand changes nothing.

The labels and flags are copied here rather than imported: a migration must keep doing what it
did when it was written, whatever the module later says.

Reversing removes nothing: category revisions are immutable (the BEFORE DELETE trigger refuses),
and a deficiency may already name one.
"""

import uuid

from django.db import migrations
from django.utils import timezone

DEFAULT_CATEGORIES = (
    ("Equipment", False),
    ("Supplies / stock", True),
    ("Vehicle", False),
    ("Other", False),
)


def seed_default_categories(apps, schema_editor):
    alias = schema_editor.connection.alias
    Organization = apps.get_model("cya_accounts", "Organization")
    DeficiencyCategory = apps.get_model("cya_deficiencies", "DeficiencyCategory")
    now = timezone.now()
    for organization_id in Organization.objects.using(alias).values_list("pk", flat=True):
        categories = DeficiencyCategory.objects.using(alias).filter(organization_id=organization_id)
        if categories.exists():
            continue
        DeficiencyCategory.objects.using(alias).bulk_create(
            DeficiencyCategory(
                id=str(uuid.uuid4()),
                organization_id=organization_id,
                stable_category_id=str(uuid.uuid4()),
                revision=1,
                label=label,
                supply_related=supply_related,
                effective_at=now,
            )
            for label, supply_related in DEFAULT_CATEGORIES
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_deficiencies", "0002_database_rules"),
    ]

    operations = [
        migrations.RunPython(seed_default_categories, migrations.RunPython.noop),
    ]
