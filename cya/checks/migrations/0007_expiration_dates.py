"""A check of a vehicle's item can hold its expiration date (SPEC 7.10 EXD-1, EXD-3, issue #880).

`observed_date` was only for an asset's date item; now a vehicle's item that tracks expiration
uses it too, and `date_reading` says whether such a check has one and, if not, why. Earlier
checks have neither.
The day that a date is compared with is a day in the agency's time zone, so only the command
judges it.
"""

from django.db import migrations, models


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it drops anything, while a vehicle's check has a date or reason."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM `check_record` WHERE `asset_id` IS NULL"
            " AND (`observed_date` IS NOT NULL OR `date_reading` IS NOT NULL))"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_checks while a vehicle's check has an expiration date or a "
                "reason for none (issue #880)"
            )


def _subject():
    return models.CheckConstraint(
        condition=models.Q(
            models.Q(
                ("item__isnull", False),
                ("vehicle__isnull", False),
                ("asset_id__isnull", True),
                ("asset_item_id__isnull", True),
                ("asset_item_version_id__isnull", True),
                ("place_kind__isnull", True),
                ("place_location_id__isnull", True),
                ("place_name__isnull", True),
                ("place_vehicle_id__isnull", True),
            ),
            models.Q(
                ("asset_id__isnull", False),
                ("asset_item_id__isnull", False),
                ("asset_item_version_id__isnull", False),
                ("place_kind__isnull", False),
                ("checklist_version__isnull", True),
                ("item__isnull", True),
                ("item_def__isnull", True),
                ("item_requirement_version__isnull", True),
                ("kit__isnull", True),
                ("kit_assignment_event__isnull", True),
                ("kit_definition_item__isnull", True),
                ("kit_requirement__isnull", True),
                ("paper_entry_batch__isnull", True),
                ("performed_at__isnull", True),
                ("vehicle__isnull", True),
                ("kit_presence", False),
                models.Q(("outcome", "NOT_APPLICABLE"), _negated=True),
            ),
            _connector="OR",
        ),
        name="check_one_subject",
    )


class Migration(migrations.Migration):
    dependencies = [("cya_checks", "0006_asset_links")]

    operations = [
        migrations.RemoveConstraint(model_name="checkrecord", name="check_one_subject"),
        migrations.AddConstraint(model_name="checkrecord", constraint=_subject()),
        migrations.AddField(
            model_name="checkrecord",
            name="date_reading",
            field=models.CharField(max_length=10, null=True),
        ),
        migrations.AddConstraint(
            model_name="checkrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("asset_id__isnull", False), ("date_reading__isnull", True)),
                    models.Q(
                        ("asset_id__isnull", True),
                        ("date_reading__isnull", True),
                        ("observed_date__isnull", True),
                    ),
                    models.Q(
                        ("asset_id__isnull", True),
                        ("kit_presence", False),
                        ("date_reading__isnull", False),
                        ("kit_requirement__isnull", True),
                        models.Q(("outcome", "UNABLE_TO_INSPECT"), _negated=True),
                        models.Q(
                            models.Q(("date_reading", "DATED"), ("observed_date__isnull", False)),
                            models.Q(
                                ("date_reading", "UNREADABLE"),
                                ("observed_date__isnull", True),
                                ("outcome", "FAILED"),
                            ),
                            models.Q(("date_reading", "NO_UNITS"), ("observed_date__isnull", True)),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="check_date_or_reason",
            ),
        ),
        migrations.AddIndex(
            model_name="checkrecord",
            index=models.Index(
                fields=["organization", "vehicle", "item", "kit", "date_reading", "recorded_at"],
                name="check_vehicle_item_date",
            ),
        ),
        # date_reading comes first because no foreign key starts with it. An index that starts with
        # kit, or with organization and kit, takes the place of a foreign key's own index: MariaDB
        # drops that one, and then the undo is refused or leaves another schema.
        migrations.AddIndex(
            model_name="checkrecord",
            index=models.Index(
                fields=["date_reading", "kit", "item", "recorded_at"],
                name="check_kit_item_date",
            ),
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
