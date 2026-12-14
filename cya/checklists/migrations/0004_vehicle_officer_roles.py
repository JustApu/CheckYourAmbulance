"""Admit the Vehicle Officer role in this app's role CHECKs (SPEC 15.6.0, issue #535).

See cya.core.role_widening: each CHECK is rewritten from the text its own migration installed.
Reversing restores the four-role text and fails while any row names a Vehicle Officer.
"""

import importlib

from django.db import migrations

from cya.core.role_widening import widen_checks

_RULES_0 = importlib.import_module("cya.checklists.migrations.0002_database_rules")
_RULES_1 = importlib.import_module("cya.checklists.migrations.0003_item_alias")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checklists", "0003_item_alias"),
    ]

    operations = [
        # 0003_item_alias lists (name, condition) pairs, all on item_alias.
        widen_checks(
            _RULES_0.CHECKS
            + [("item_alias", name, condition) for name, condition in _RULES_1.CHECKS]
        ),
    ]
