"""Contact messages and their tickets (SPEC 12.1.0 TEN-16; issue #425). Routing only.

routing_contact_ticket holds each message sent through the CheckYour website's contact form: the
instant received, the sender's name and email, the message, the state and
the classification. message_id, the id the website's contact handler made, is unique, so a
repeated delivery stores nothing new. routing_contact_ticket_entry holds replies sent, replies
received (pasted by an administrator) and notes. routing_contact_retention holds each
classification's retention period, and the default's, seeded here at three years (36 months)
each (owner, 2026-12-05).

All three are mutable through the audited ticket services (cya.routing.tickets): deleting a spam
ticket or the end of its retention period empties its content and deletes its entries; the routing
audit events stay. Reversing is refused once any ticket exists.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

RETENTION_KEYS = ("DEFAULT", "SPAM", "PRIVACY", "SALES", "SUPPORT", "OTHER")
DEFAULT_MONTHS = 36


def seed_retention(apps, schema_editor):
    retention = apps.get_model("cya_routing", "ContactRetention")
    alias = schema_editor.connection.alias
    for key in RETENTION_KEYS:
        retention.objects.using(alias).get_or_create(
            classification=key, defaults={"months": DEFAULT_MONTHS}
        )


def refuse_reverse_with_tickets(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM `routing_contact_ticket`")
        if cursor.fetchone()[0]:
            raise RuntimeError("cannot reverse while contact tickets exist")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0010_troubleshoot_view_as"),
    ]

    operations = [
        migrations.CreateModel(
            name="ContactRetention",
            fields=[
                (
                    "classification",
                    models.CharField(
                        choices=[
                            ("DEFAULT", "Unclassified (default)"),
                            ("SPAM", "Spam"),
                            ("PRIVACY", "Privacy"),
                            ("SALES", "Sales"),
                            ("SUPPORT", "Support"),
                            ("OTHER", "Other"),
                        ],
                        max_length=8,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("months", models.PositiveSmallIntegerField(default=36)),
            ],
            options={
                "db_table": "routing_contact_retention",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "classification__in",
                                ["DEFAULT", "SPAM", "PRIVACY", "SALES", "SUPPORT", "OTHER"],
                            )
                        ),
                        name="routing_contact_retention_key",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("months__gte", 1), ("months__lte", 1200)),
                        name="routing_contact_retention_months",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ContactTicket",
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
                    "message_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, unique=True
                    ),
                ),
                ("received_at", models.DateTimeField()),
                ("sender_name", models.CharField(blank=True, default="", max_length=200)),
                ("sender_email", models.CharField(blank=True, default="", max_length=254)),
                ("message", models.TextField(blank=True, default="")),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("NEW", "New"),
                            ("OPEN", "Open"),
                            ("ANSWERED", "Answered"),
                            ("CLOSED", "Closed"),
                        ],
                        default="NEW",
                        max_length=8,
                    ),
                ),
                (
                    "classification",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("SPAM", "Spam"),
                            ("PRIVACY", "Privacy"),
                            ("SALES", "Sales"),
                            ("SUPPORT", "Support"),
                            ("OTHER", "Other"),
                        ],
                        max_length=8,
                        null=True,
                    ),
                ),
                ("last_event_at", models.DateTimeField()),
                ("content_removed_at", models.DateTimeField(blank=True, null=True)),
                (
                    "content_removed_by",
                    models.CharField(
                        blank=True,
                        choices=[("DELETED", "Deleted"), ("RETENTION", "Retention period ended")],
                        default="",
                        max_length=9,
                    ),
                ),
            ],
            options={
                "db_table": "routing_contact_ticket",
                "indexes": [
                    models.Index(fields=["received_at"], name="routing_contact_received"),
                    models.Index(
                        fields=["content_removed_at", "last_event_at"],
                        name="routing_contact_retention",
                    ),
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "id__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            )
                        ),
                        name="routing_contact_id_uuid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "message_id__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            )
                        ),
                        name="routing_contact_message_id_uuid",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("state__in", ["NEW", "OPEN", "ANSWERED", "CLOSED"])),
                        name="routing_contact_state",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("classification__isnull", True),
                            (
                                "classification__in",
                                ["SPAM", "PRIVACY", "SALES", "SUPPORT", "OTHER"],
                            ),
                            _connector="OR",
                        ),
                        name="routing_contact_classification",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("content_removed_at__isnull", True), ("content_removed_by", "")
                            ),
                            models.Q(
                                ("content_removed_at__isnull", False),
                                ("content_removed_by__in", ["DELETED", "RETENTION"]),
                                ("message", ""),
                                ("sender_email", ""),
                                ("sender_name", ""),
                            ),
                            _connector="OR",
                        ),
                        name="routing_contact_removed",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ContactTicketEntry",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_ordered_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("REPLY_SENT", "Reply sent"),
                            ("REPLY_RECEIVED", "Reply received by email"),
                            ("NOTE", "Note"),
                            ("REPLY_PENDING", "Reply being sent"),
                        ],
                        max_length=14,
                    ),
                ),
                ("body", models.TextField()),
                ("created_at", models.DateTimeField()),
                (
                    "administrator",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_routing.systemadministrator",
                    ),
                ),
                (
                    "ticket",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="entries",
                        to="cya_routing.contactticket",
                    ),
                ),
            ],
            options={
                "db_table": "routing_contact_ticket_entry",
                "indexes": [
                    models.Index(fields=["ticket", "created_at"], name="routing_contact_entry")
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("kind__in", ["REPLY_SENT", "REPLY_RECEIVED", "NOTE", "REPLY_PENDING"])
                        ),
                        name="routing_contact_entry_kind",
                    )
                ],
            },
        ),
        migrations.RunPython(seed_retention, migrations.RunPython.noop),
        # Last, so that on reverse it runs first and refuses before anything is dropped.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_tickets),
    ]
