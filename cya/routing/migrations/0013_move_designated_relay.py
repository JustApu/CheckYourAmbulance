"""Move the designated organization's relay to the server relay (SPEC 13.0.0 DEP-13; issue #445).

Before 13.0.0, host alerts used the relay and recipients of one organization, designated in
routing_host_alert_relay_agency and stored in that agency's own mail_relay row. This migration
copies them into routing_server_relay, so host alerts continue without a gap, then drops the
designation (AC-38(7)):

- the relay settings and the operator and deputy addresses are copied as they are;
- the stored password is decrypted and encrypted again under the app host's mail relay key
  (CYA_MAIL_RELAY_KEY), so nobody re-enters it. If a password is stored and the key cannot read
  it, the migration stops before changing anything; set the key and run it again;
- nothing is copied when no organization is designated, when it has no relay saved, or when it is
  closed (its database may be gone). The designation is dropped in every case.

It reads the agency's row with plain SQL, so later changes to the agency model cannot change what
it reads. Running it again after a partial run is safe: a server relay already present is kept.
Reversing is refused once the server relay is set.

Agency migration cya_notifications 0008 (#452) later drops the two address columns. It refuses to
drop an address unless this migration is recorded, so an agency without the columns held none to
move: when they are absent (a routing database restored to before 0013, say), the move reads both
as empty lists instead of failing.
"""

import json

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, connections, migrations

COLUMNS = (
    "host",
    "port",
    "tls_mode",
    "auth_mode",
    "username",
    "password_ciphertext",
    "sender",
)
# Read when present: cya_notifications 0008 drops them (#452).
ADDRESS_COLUMNS = ("operator_addresses", "deputy_addresses")


class RelayMoveRefused(RuntimeError):
    """The designated relay cannot be moved; nothing was changed."""


def _fernet():
    key = getattr(settings, "CYA_MAIL_RELAY_KEY", "")
    if not key:
        return None
    try:
        return Fernet(key.encode() if isinstance(key, str) else key)
    except (TypeError, ValueError):
        return None


def reencrypt(ciphertext):
    """The password encrypted again under the app host's key; "" stays ""."""
    if not ciphertext:
        return ""
    fernet = _fernet()
    if fernet is None:
        raise RelayMoveRefused(
            "the designated relay has a stored password but CYA_MAIL_RELAY_KEY is missing or not a "
            "valid key; set it and run the migration again"
        )
    try:
        password = fernet.decrypt(ciphertext.encode())
    except InvalidToken:
        raise RelayMoveRefused(
            "the designated relay's stored password cannot be read with CYA_MAIL_RELAY_KEY; set the "
            "key it was saved under and run the migration again"
        ) from None
    return fernet.encrypt(password).decode()


def _addresses(value):
    if isinstance(value, (bytes, bytearray)):
        value = value.decode()
    if isinstance(value, str):
        value = json.loads(value)
    return [str(address) for address in value or []]


def read_agency_relay(agency_id, database_name):
    """The agency's mail_relay row as a dict, or None. Read only, with plain SQL."""
    from cya.routing.context import use_agency

    with use_agency(agency_id, database_name):
        with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
            cursor.execute(
                "SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'mail_relay' AND COLUMN_NAME IN (%s, %s)",
                list(ADDRESS_COLUMNS),
            )
            present = {name for (name,) in cursor.fetchall()}
            columns = COLUMNS + tuple(name for name in ADDRESS_COLUMNS if name in present)
            cursor.execute(
                f"SELECT {', '.join(columns)} FROM `mail_relay` WHERE organization_id = %s",
                [agency_id],
            )
            row = cursor.fetchone()
    if row is None:
        return None
    values = dict(zip(columns, row, strict=True))
    for name in ADDRESS_COLUMNS:
        values[name] = _addresses(values.get(name))
    return values


def move_designated_relay(apps, schema_editor):
    alias = schema_editor.connection.alias
    selection_model = apps.get_model("cya_routing", "HostAlertRelayAgency")
    agency_model = apps.get_model("cya_routing", "Agency")
    server_relay = apps.get_model("cya_routing", "ServerRelay")
    selection = selection_model.objects.using(alias).first()
    if selection is None:
        return
    if not server_relay.objects.using(alias).exists():
        agency = agency_model.objects.using(alias).get(pk=selection.agency_id)
        if agency.state != "CLOSED":
            found = read_agency_relay(str(agency.pk), agency.database_name)
            if found is not None:
                found["password_ciphertext"] = (
                    reencrypt(found["password_ciphertext"])
                    if found["auth_mode"] == "PASSWORD"
                    else ""
                )
                if found["auth_mode"] != "PASSWORD":
                    found["username"] = ""
                server_relay.objects.using(alias).create(id=1, revision=1, **found)
    selection_model.objects.using(alias).all().delete()


def refuse_reverse_with_relay(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM `routing_server_relay`")
        if cursor.fetchone()[0]:
            raise RuntimeError("cannot reverse while the server relay is set")


class Migration(migrations.Migration):
    dependencies = [("cya_routing", "0012_server_relay")]

    operations = [
        migrations.RunPython(move_designated_relay, migrations.RunPython.noop),
        migrations.DeleteModel(name="HostAlertRelayAgency"),
        # Keep last: in reverse it runs first, before anything is recreated.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_relay),
    ]
