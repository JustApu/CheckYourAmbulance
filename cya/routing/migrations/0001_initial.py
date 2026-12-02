"""The routing database's agency table (SPEC 9.0.0 TEN-2; issue #363). Routing database only."""

from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Agency",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("ACTIVE", "Active"),
                            ("SUSPENDED", "Suspended"),
                            ("CLOSED", "Closed"),
                        ],
                        default="ACTIVE",
                        max_length=10,
                    ),
                ),
                (
                    "database_name",
                    models.CharField(db_collation="ascii_bin", max_length=64, unique=True),
                ),
            ],
            options={
                "db_table": "routing_agency",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(state__in=["ACTIVE", "SUSPENDED", "CLOSED"]),
                        name="routing_agency_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(database_name__regex="^cyaa[0-9a-f]{32}$"),
                        name="routing_agency_database_name",
                    ),
                ],
            },
        ),
    ]
