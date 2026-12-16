"""An item's own expiration warning intervals (SPEC 18.0.0 EXW-1, EXW-4; issue #601).

catalog_item.expiry_warning_days: None uses Inventory's intervals; otherwise 0 to 5 days, distinct,
whole, 1 to 365 and largest first. The catalog commands keep that and the CHECK enforces it for any
write. Only Inventory items have one. Reversing refuses while any item has its own intervals.
"""

from django.db import migrations, models

COLUMN = "`expiry_warning_days`"
MAX_INTERVALS = 5


def _day(index):
    return f"cast(json_value({COLUMN}, '$[{index}]') as signed)"


def _position(index):
    """Element ``index``, when present: a whole number of days from 1 to 365, and below the one
    before it, so the list is distinct and largest first (EXW-1)."""
    rule = (
        f"json_type(json_extract({COLUMN}, '$[{index}]')) = 'INTEGER' "
        f"and {_day(index)} between 1 and 365"
    )
    if index:
        rule += f" and {_day(index)} < {_day(index - 1)}"
    return f"(json_length({COLUMN}) <= {index} or ({rule}))"


WARNING_DAYS = (
    f"{COLUMN} is null or (json_type({COLUMN}) = 'ARRAY' "
    f"and json_length({COLUMN}) <= {MAX_INTERVALS} and "
    + " and ".join(_position(index) for index in range(MAX_INTERVALS))
    + ")"
)


def refuse_reverse_with_overrides(apps, schema_editor):
    """Refuse to reverse while an item has its own intervals; it runs first on reverse."""
    item = apps.get_model("cya_inventory", "CatalogItem")
    if (
        item.objects.using(schema_editor.connection.alias)
        .filter(expiry_warning_days__isnull=False)
        .exists()
    ):
        raise RuntimeError(
            "cannot reverse cya_inventory 0021 while catalog items have their own expiration "
            "warning intervals (issue #601)"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_inventory", "0020_discrepancy_rules"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="catalogitem",
            name="catalog_item_inventory_settings",
        ),
        migrations.AddField(
            model_name="catalogitem",
            name="expiry_warning_days",
            field=models.JSONField(null=True),
        ),
        migrations.AddConstraint(
            model_name="catalogitem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("expiry_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                        ("kind", "INVENTORY"),
                        ("lot_policy__in", ("NOT_TRACKED", "OPTIONAL", "REQUIRED")),
                        ("tracking_mode__in", ("CONSUMABLE", "RETURNABLE", "INDIVIDUAL")),
                    ),
                    models.Q(
                        models.Q(("kind", "INVENTORY"), _negated=True),
                        ("expiry_policy__isnull", True),
                        ("expiry_warning_days__isnull", True),
                        ("lot_policy__isnull", True),
                        ("tracking_mode__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="catalog_item_inventory_settings",
            ),
        ),
        migrations.RunSQL(
            "ALTER TABLE `catalog_item` ADD CONSTRAINT `cya_catalog_item_warning_days` "
            f"CHECK ({WARNING_DAYS})",
            "ALTER TABLE `catalog_item` DROP CONSTRAINT `cya_catalog_item_warning_days`",
        ),
        # Last, so it runs first on reverse.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_overrides),
    ]
