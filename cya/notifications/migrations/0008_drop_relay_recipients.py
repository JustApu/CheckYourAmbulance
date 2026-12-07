"""Drop the unused alert recipients from the agency relay (issue #452, after SPEC 13.0.0 #445).

Since 13.0.0 the host-alert recipients live in the routing database (routing_server_relay), and an
agency relay has none. Routing migration cya_routing 0013 copied the designated agency's
operator_addresses and deputy_addresses there; this migration removes both columns.

Order guard: if any row still holds an address, the routing database must show cya_routing 0013
applied, or those addresses could be the only copy of the host-alert recipients. Otherwise the
migration stops before changing anything; run `migrate --database routing` first (the runbook's
order), then migrate the agencies again. A relay with no addresses needs no check, so a new or
empty agency database never reads the routing database.

Reversing adds both columns back, empty: the addresses are not restored (nothing reads them).
"""

from django.db import DatabaseError, connections, migrations

ROUTING_MIGRATION = ("cya_routing", "0013_move_designated_relay")


class RecipientsNotMoved(RuntimeError):
    """An agency relay holds addresses that routing migration 0013 has not moved yet."""


def addresses_held(connection):
    """How many mail_relay rows hold an operator or deputy address."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) FROM `mail_relay` WHERE JSON_LENGTH(operator_addresses) > 0 "
            "OR JSON_LENGTH(deputy_addresses) > 0"
        )
        return cursor.fetchone()[0]


def routing_moved():
    """Whether the routing database records cya_routing 0013 as applied."""
    from cya.routing.context import ROUTING_ALIAS

    try:
        with connections[ROUTING_ALIAS].cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*) FROM `django_migrations` WHERE app = %s AND name = %s",
                list(ROUTING_MIGRATION),
            )
            return cursor.fetchone()[0] > 0
    except DatabaseError:
        return False


def require_routing_moved(apps, schema_editor):
    held = addresses_held(schema_editor.connection)
    if held and not routing_moved():
        raise RecipientsNotMoved(
            f"{held} mail relay row(s) still hold alert recipients and the routing database does "
            "not show cya_routing 0013 applied; run `migrate --database routing` first, then "
            "migrate the agencies again"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_notifications", "0007_notification_requeue_guards")]

    operations = [
        # First: the check runs before either column is dropped. Reversing has nothing to refuse
        # (the columns come back empty), so its reverse is a no-op.
        migrations.RunPython(require_routing_moved, migrations.RunPython.noop),
        migrations.RemoveField(model_name="mailrelay", name="operator_addresses"),
        migrations.RemoveField(model_name="mailrelay", name="deputy_addresses"),
    ]
