"""Inventory notifications and digests (SPEC IRP-1, NOT-6; issue #602 part A).

- notification_pref.frequency: IMMEDIATE (every existing row), DAILY or WEEKLY; only an EMAIL
  pair may hold a digest frequency (CHECK notif_pref_frequency).
- notification_outbox.digest_due_at: when a held digest email is due; NULL for every other row,
  and only an EMAIL row may have one (CHECK notif_outbox_digest).
- notification_delivery_event: the closed error codes gain NOT_VISIBLE and PREFERENCE_DISABLED
  (the CHECK notif_delivery_error is rewritten).
- notification_recipient_rule: the recipient kinds gain LOCATION_PERMISSION.
- notification_recipient_target (M): the roles, custom roles and users named as recipients of
  one event, with organization-pair foreign keys and a UUID check like 0002's.

Every operation reverses exactly. The refuse-reverse guard is the last operation, so on reverse
it runs first: it refuses while any data the old schema cannot hold exists.
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

UUID_CHECK = (
    "cast(`id` as char charset binary) regexp "
    "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
)

# (constraint, statement), in creation order; each reverses by name.
FOREIGN_KEYS = [
    (
        "cya_notif_notification_recipient_target_user_id_org_fk",
        "ALTER TABLE `notification_recipient_target` ADD CONSTRAINT `cya_notif_notification_recipient_target_user_id_org_fk` FOREIGN KEY (organization_id,user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "cya_notif_notification_recipient_target_custom_role_id_org_fk",
        "ALTER TABLE `notification_recipient_target` ADD CONSTRAINT `cya_notif_notification_recipient_target_custom_role_id_org_fk` FOREIGN KEY (organization_id,custom_role_id) REFERENCES `custom_role` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]
OLD_ERROR_CODES = ("TRANSIENT", "REJECTED", "INVALID_ADDRESS", "UNAVAILABLE", "UNKNOWN")
NEW_ERROR_CODES = (*OLD_ERROR_CODES, "NOT_VISIBLE", "PREFERENCE_DISABLED")
OLD_RECIPIENT_KINDS = (
    "ASSIGNEE",
    "REPORTER",
    "REQUESTER",
    "PARTICIPANTS",
    "SUPERVISORS",
    "ADMINISTRATORS",
    "VEHICLE_CREW",
    "PERSON",
)
NEW_RECIPIENT_KINDS = (*OLD_RECIPIENT_KINDS, "LOCATION_PERMISSION")
TARGET_ROLES = ("CREW", "SUPERVISOR", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "ADMINISTRATOR")


def delivery_error(codes):
    return models.CheckConstraint(
        condition=(
            models.Q(outcome="SENT", error_code__isnull=True)
            | (~models.Q(outcome="SENT") & models.Q(error_code__isnull=False, error_code__in=codes))
        ),
        name="notif_delivery_error",
    )


def recipient_kind(kinds):
    return models.CheckConstraint(
        condition=models.Q(recipient__in=kinds), name="notif_recipient_kind"
    )


def refuse_reverse_with_new_data(apps, schema_editor):
    """Refuse to reverse while data only this migration's schema can hold exists (issue #602).

    The migration's last operation, so on reverse it runs first, before any column, table or
    CHECK is removed.
    """
    alias = schema_editor.connection.alias

    def model(name):
        return apps.get_model("cya_notifications", name)._default_manager.using(alias)

    found = [
        (model("NotificationRecipientTarget").exists(), "notification_recipient_target holds rows"),
        (
            model("NotificationPref").exclude(frequency="IMMEDIATE").exists(),
            "a notification preference holds a digest frequency",
        ),
        (
            model("NotificationOutbox").filter(digest_due_at__isnull=False).exists(),
            "an email is or was held for a digest",
        ),
        (
            model("NotificationDeliveryEvent")
            .filter(error_code__in=("NOT_VISIBLE", "PREFERENCE_DISABLED"))
            .exists(),
            "a delivery event uses NOT_VISIBLE or PREFERENCE_DISABLED",
        ),
        (
            model("NotificationRecipientRule").filter(recipient="LOCATION_PERMISSION").exists(),
            "a recipient rule names LOCATION_PERMISSION",
        ),
    ]
    for present, why in found:
        if present:
            raise RuntimeError(
                f"cannot reverse cya_notifications 0003 while {why} (issue #602); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_authorization", "0004_custom_roles"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_notifications", "0002_database_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="notificationpref",
            name="frequency",
            field=models.CharField(default="IMMEDIATE", max_length=10),
        ),
        migrations.AddConstraint(
            model_name="notificationpref",
            constraint=models.CheckConstraint(
                condition=models.Q(frequency__in=("IMMEDIATE", "DAILY", "WEEKLY"))
                & (models.Q(frequency="IMMEDIATE") | models.Q(channel="EMAIL")),
                name="notif_pref_frequency",
            ),
        ),
        migrations.AddField(
            model_name="notificationoutbox",
            name="digest_due_at",
            field=models.DateTimeField(default=None, null=True),
        ),
        migrations.AddConstraint(
            model_name="notificationoutbox",
            constraint=models.CheckConstraint(
                condition=models.Q(digest_due_at__isnull=True) | models.Q(channel="EMAIL"),
                name="notif_outbox_digest",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="notificationdeliveryevent", name="notif_delivery_error"
        ),
        migrations.AddConstraint(
            model_name="notificationdeliveryevent", constraint=delivery_error(NEW_ERROR_CODES)
        ),
        migrations.RemoveConstraint(
            model_name="notificationrecipientrule", name="notif_recipient_kind"
        ),
        migrations.AddConstraint(
            model_name="notificationrecipientrule",
            constraint=recipient_kind(NEW_RECIPIENT_KINDS),
        ),
        migrations.CreateModel(
            name="NotificationRecipientTarget",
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
                ("event_type", models.CharField(max_length=64)),
                ("kind", models.CharField(max_length=12)),
                ("built_in_role", models.CharField(default=None, max_length=20, null=True)),
                ("enabled", models.BooleanField(default=True)),
                (
                    "custom_role",
                    models.ForeignKey(
                        default=None,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_authorization.customrole",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        default=None,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
            ],
            options={
                "db_table": "notification_recipient_target",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "event_type", "built_in_role"),
                        name="notif_target_role_unique",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "event_type", "custom_role"),
                        name="notif_target_custom_unique",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "event_type", "user"),
                        name="notif_target_user_unique",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(event_type__regex=r"^[a-z][a-z0-9_.]{0,63}$"),
                        name="notif_target_event",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(enabled__in=[True, False]), name="notif_target_bool"
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(
                                kind="ROLE",
                                built_in_role__in=TARGET_ROLES,
                                custom_role__isnull=True,
                                user__isnull=True,
                            )
                            | models.Q(
                                kind="CUSTOM_ROLE",
                                built_in_role__isnull=True,
                                custom_role__isnull=False,
                                user__isnull=True,
                            )
                            | models.Q(
                                kind="USER",
                                built_in_role__isnull=True,
                                custom_role__isnull=True,
                                user__isnull=False,
                            )
                        ),
                        name="notif_target_reference",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[sql for _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `notification_recipient_target` DROP FOREIGN KEY `{name}`"
                for name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                "ALTER TABLE `notification_recipient_target` ADD CONSTRAINT "
                f"`cya_notif_notification_recipient_target_uuid` CHECK ({UUID_CHECK})"
            ],
            reverse_sql=[
                "ALTER TABLE `notification_recipient_target` DROP CONSTRAINT "
                "`cya_notif_notification_recipient_target_uuid`"
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_new_data),
    ]
