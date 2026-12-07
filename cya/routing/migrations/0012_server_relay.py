"""The server relay and operations-alert recipients (SPEC 13.0.0 DEP-13, TEN-2; issue #445).

routing_server_relay holds one row: the relay host alerts are sent through and the operator and
deputy addresses they reach. Migration 0013 fills it from the organization designated before
13.0.0, then removes the designation. Reversing is refused once the row exists.
"""

from django.db import migrations, models


def refuse_reverse_with_relay(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM `routing_server_relay`")
        if cursor.fetchone()[0]:
            raise RuntimeError("cannot reverse while the server relay is set")


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0011_contact_tickets")]

    operations = [
        migrations.CreateModel(
            name="ServerRelay",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("host", models.CharField(max_length=253)),
                ("port", models.PositiveIntegerField()),
                ("tls_mode", models.CharField(max_length=8)),
                ("auth_mode", models.CharField(max_length=8)),
                ("username", models.CharField(blank=True, default="", max_length=254)),
                ("password_ciphertext", models.TextField(blank=True, default="")),
                ("sender", models.CharField(max_length=254)),
                ("operator_addresses", models.JSONField(default=list)),
                ("deputy_addresses", models.JSONField(default=list)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "routing_server_relay",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("id", 1)), name="routing_server_relay_singleton"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("tls_mode__in", ("STARTTLS", "TLS"))),
                        name="routing_server_relay_tls",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("auth_mode__in", ("PASSWORD", "IP"))),
                        name="routing_server_relay_auth",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("port__gte", 1), ("port__lte", 65535)),
                        name="routing_server_relay_port",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("auth_mode", "IP"), _negated=True),
                            models.Q(("password_ciphertext", ""), ("username", "")),
                            _connector="OR",
                        ),
                        name="routing_server_relay_ip_no_secret",
                    ),
                ],
            },
        ),
        # Keep last: in reverse it runs first, before the table is dropped.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_relay),
    ]
