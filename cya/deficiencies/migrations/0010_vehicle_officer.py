"""The Vehicle Officer (SPEC 15.6.0, issue #535) in the deficiency tables.

- deficiency_category gains vehicle_related, false on every existing revision: an Administrator
  marks a category through the audited configuration command, so no right appears unasked.
- The role CHECKs from 0002, and the photo-record role CHECKs from 0007 (issue #343), admit
  VEHICLE_OFFICER (cya.core.role_widening).
- cya_deficiency_event_bi, which repeats SPEC 3.3 for deficiency events, lets a Vehicle Officer
  assign, set deadlines and start work, and update the dependency or add notes, on a deficiency
  whose pinned category is vehicle-related; request an extension on one assigned to them; and be
  an assignee (DEF-4). Each rewrite is checked to apply exactly once.
- Reversing is refused while a category revision is vehicle-related (the guard is last, so it
  runs first on reverse); the CHECKs also refuse while any row names a Vehicle Officer.
"""

import importlib

from django.db import migrations, models

from cya.core.role_widening import replace_trigger, widen_checks

_RULES = importlib.import_module("cya.deficiencies.migrations.0002_database_rules")
_PHOTO = importlib.import_module("cya.deficiencies.migrations.0007_photo_identity_checks")
PHOTO_ROLE_CHECKS = [
    (table, f"cya_{table}_roles", _PHOTO.ROLE_CONDITION) for table in _PHOTO.UUID_COLUMNS
]
TRIGGER = "cya_deficiency_event_bi"
OLD = _RULES.TRIGGERS[TRIGGER]

_CATEGORY = (
    " AND EXISTS (SELECT 1 FROM deficiency d\n"
    "  JOIN deficiency_category c ON c.id=d.category_version_id\n"
    "  WHERE d.id=NEW.deficiency_id AND d.organization_id=NEW.organization_id AND c.{flag})"
)
_SUPPLY = (
    "(JSON_CONTAINS(NEW.actor_roles_at_time,'\"SUPPLY_OFFICER\"')"
    + _CATEGORY.format(flag="supply_related")
    + ")"
)
_VEHICLE = (
    "(JSON_CONTAINS(NEW.actor_roles_at_time,'\"VEHICLE_OFFICER\"')"
    + _CATEGORY.format(flag="vehicle_related")
    + ")"
)
_ASSIGNED = (
    " AND EXISTS (SELECT 1 FROM deficiency_projection p\n"
    "  WHERE p.deficiency_id=NEW.deficiency_id AND p.organization_id=NEW.organization_id\n"
    "  AND p.assignee_id=NEW.actor_user_id))"
)
REWRITES = (
    # Assign, set a deadline, start work; update the dependency or add a note (2 places).
    (_SUPPLY, _SUPPLY + "\n OR " + _VEHICLE, 2),
    # Request an extension on a deficiency assigned to them.
    (
        "(JSON_CONTAINS(NEW.actor_roles_at_time,'\"SUPPLY_OFFICER\"')" + _ASSIGNED,
        "(JSON_CONTAINS(NEW.actor_roles_at_time,'\"SUPPLY_OFFICER\"')"
        + _ASSIGNED
        + "\n OR (JSON_CONTAINS(NEW.actor_roles_at_time,'\"VEHICLE_OFFICER\"')"
        + _ASSIGNED,
        1,
    ),
    # DEF-4: the assignee's roles.
    (
        "g.role IN ('CREW','EMT','SUPERVISOR','SUPPLY_OFFICER')",
        "g.role IN ('CREW','EMT','SUPERVISOR','SUPPLY_OFFICER','VEHICLE_OFFICER')",
        1,
    ),
    (
        "'the assignee is not an active Crew, Supervisor or Supply Officer'",
        "'the assignee is not an active Crew, Supervisor, Supply Officer or Vehicle Officer'",
        1,
    ),
)


def rewrite(sql):
    for old, new, count in REWRITES:
        if sql.count(old) != count:
            raise ValueError(f"expected {count} of {old[:60]!r} in {TRIGGER}")
        sql = sql.replace(old, new)
    return sql


NEW = rewrite(OLD)


def refuse_reverse_with_vehicle_categories(apps, schema_editor):
    """Dropping the column would erase an Administrator's audited choice."""
    DeficiencyCategory = apps.get_model("cya_deficiencies", "DeficiencyCategory")
    rows = DeficiencyCategory.objects.using(schema_editor.connection.alias)
    if rows.filter(vehicle_related=True).exists():
        raise RuntimeError("cannot reverse while a category revision is vehicle-related")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_deficiencies", "0009_restore_implied_photo_removal"),
    ]

    operations = [
        migrations.AddField(
            model_name="deficiencycategory",
            name="vehicle_related",
            field=models.BooleanField(default=False),
        ),
        migrations.AddConstraint(
            model_name="deficiencycategory",
            constraint=models.CheckConstraint(
                condition=models.Q(("vehicle_related__in", [True, False])),
                name="defcat_vehicle_bool",
            ),
        ),
        widen_checks(_RULES.CHECKS),
        widen_checks(PHOTO_ROLE_CHECKS),
        replace_trigger(TRIGGER, OLD, NEW),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_vehicle_categories),
    ]
