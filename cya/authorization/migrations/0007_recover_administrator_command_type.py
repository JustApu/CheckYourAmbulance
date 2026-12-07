"""Let a system operator's recovery grant an agency Administrator (issue #453).

A system administrator (console) or the operator (server command) adds an Administrator to an
agency whose own Administrators cannot (owner decisions, 2026-12-06). The agency writes one
RECOVER_ADMINISTRATOR receipt, attributed to the service identity "system-admin.recovery", and
the role grants of that recovery link to it. The insert guard otherwise stays exactly as in 0006;
reversing restores 0006's guard.
"""

from importlib import import_module

from django.db import migrations

previous = import_module("cya.authorization.migrations.0006_user_accounts_create_command_type")

GUARD_REVERSE = previous.GUARD_FORWARD
GUARD_FORWARD = GUARD_REVERSE.replace(
    "'INITIAL_EMT', 'USER_ACCOUNTS_CREATE')",
    "'INITIAL_EMT', 'USER_ACCOUNTS_CREATE', 'RECOVER_ADMINISTRATOR')",
)
assert GUARD_FORWARD != GUARD_REVERSE


class Migration(migrations.Migration):
    dependencies = [
        ("cya_authorization", "0006_user_accounts_create_command_type"),
    ]

    operations = [
        migrations.RunSQL(
            [
                "DROP TRIGGER cya_role_integrity_bi",
                GUARD_FORWARD,
            ],
            [
                "DROP TRIGGER cya_role_integrity_bi",
                GUARD_REVERSE,
            ],
        ),
    ]
