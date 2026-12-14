"""Widen the database role lists for the Vehicle Officer role (SPEC 15.6.0, issue #535).

Every audited table has a CHECK that its `actor_roles_at_time` holds only known role codes, and a
few triggers name roles too. These were written in each app's database-rules migration with the
four built-in roles. The migrations named `*_vehicle_officer_roles` rewrite each such CHECK and
trigger from the text its own earlier migration installed, so the history keeps one source.

Migrations import this module, so it must not change behavior once released: a later role change
gets its own helper. Each rewrite must change the text it is given, or the migration fails rather
than silently installing an unchanged rule.
"""

import re

from django.db import migrations

ROLE = "VEHICLE_OFFICER"


def _bump(match):
    return f"{match.group(1)}{int(match.group(2)) + 1}"


def widen(sql):
    """Admit VEHICLE_OFFICER wherever `sql` lists the role codes, and allow one more role."""
    new = sql.replace(
        '"SUPPLY_OFFICER","ADMINISTRATOR"]', '"SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]'
    )
    new = new.replace(
        "'SUPPLY_OFFICER','ADMINISTRATOR')", "'SUPPLY_OFFICER','VEHICLE_OFFICER','ADMINISTRATOR')"
    )
    new = re.sub(r"(json_length\(`actor_roles_at_time`\) <= )(\d)", _bump, new)
    new = re.sub(r"(JSON_LENGTH\(NEW\.actor_roles_at_time\) > )(\d)", _bump, new)
    if new == sql or ROLE not in new:
        raise ValueError("no role list to widen")
    return new


def role_checks(checks):
    """The (table, name, condition) CHECKs among `checks` that list the role codes."""
    return [
        (table, name, condition)
        for table, name, condition in checks
        if "SUPPLY_OFFICER" in condition
    ]


def _replace_check(table, name, condition):
    return f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`, ADD CONSTRAINT `{name}` CHECK ({condition})"


def widen_checks(checks):
    """One RunSQL that rewrites each role CHECK in place; reversing restores the old text.

    Reversing fails while any row names a Vehicle Officer, because MariaDB validates the
    restored CHECK against existing rows: the narrower rule cannot hold again silently.
    """
    rows = role_checks(checks)
    if not rows:
        raise ValueError("no role CHECKs given")
    return migrations.RunSQL(
        sql=[_replace_check(table, name, widen(condition)) for table, name, condition in rows],
        reverse_sql=[
            _replace_check(table, name, condition) for table, name, condition in reversed(rows)
        ],
    )


def replace_trigger(name, old_sql, new_sql):
    """Swap one trigger's definition; reversing reinstalls the old one."""
    if old_sql == new_sql:
        raise ValueError(f"trigger {name} is unchanged")
    drop = f"DROP TRIGGER IF EXISTS `{name}`"
    return migrations.RunSQL(sql=[drop, new_sql], reverse_sql=[drop, old_sql])
