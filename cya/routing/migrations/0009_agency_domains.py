"""Agency-owned domain registration and verification state (SPEC TEN-2/TEN-8; issue #367)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0008_troubleshoot_access")]

    operations = [
        migrations.CreateModel(
            name="AgencyDomain",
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
                (
                    "domain",
                    models.CharField(
                        db_collation="ascii_bin", max_length=253, unique=True
                    ),
                ),
                ("verification_token", models.CharField(max_length=64)),
                ("verified_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "agency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="domains",
                        to="cya_routing.agency",
                    ),
                ),
            ],
            options={"db_table": "routing_agency_domain"},
        ),
        migrations.AddConstraint(
            model_name="agencydomain",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    domain__regex=(
                        r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
                        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
                    )
                ),
                name="routing_agency_domain_name",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencydomain",
            constraint=models.CheckConstraint(
                condition=models.Q(verification_token__regex=r"^[A-Za-z0-9_-]{32,64}$"),
                name="routing_agency_domain_token",
            ),
        ),
        migrations.CreateModel(
            name="HostAlertRelayAgency",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                (
                    "agency",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.agency",
                    ),
                ),
            ],
            options={"db_table": "routing_host_alert_relay_agency"},
        ),
        migrations.AddConstraint(
            model_name="hostalertrelayagency",
            constraint=models.CheckConstraint(
                condition=models.Q(("id", 1)), name="routing_host_relay_singleton"
            ),
        ),
    ]
