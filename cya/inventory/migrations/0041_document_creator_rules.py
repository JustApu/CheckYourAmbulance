"""Bind a new receipt or withdrawal header to its running create command, its creator and its
creation time (SPEC 10.8 MOV-1, MOV-3, 10.7 LED-5, AUD-1; issue #684; MariaDB 11.8).

- ``cya_inv_receipt_bi``: after its existing checks (a draft at revision 1, then an active receipt
  type of the agency), a receipt is inserted only by its running ``INVENTORY_RECEIPT_CREATE``
  command: the agency's receipt whose response ``receipt_id`` is the row's id, that has no
  ``inventory_receipt_event`` yet, whose actor is the row's ``created_by_id`` and whose
  ``recorded_at`` is the row's ``created_at``.
- ``cya_inv_withdrawal_bi``: after its existing draft check, the same for a withdrawal and its
  running ``INVENTORY_WITHDRAWAL_CREATE`` command (response ``withdrawal_id``,
  ``inventory_withdrawal_event``).

The create commands set the creator to the command's actor and the creation time to its receipt's
recorded_at, and the update triggers already freeze both, so the header's creator and time are
now those of its create command for good. The command decides the id before it runs and puts it
in its response; run_command appends the receipt, in the same transaction, before the command
inserts the row, and the command writes its CREATED event last, so a receipt without its event is
the running command's (a refused command rolls back all three). The id is the primary key, so a
receipt admits one row.

The triggers' current text is taken from the migrations that last wrote them
(0027_receipt_type_rules for ``cya_inv_receipt_bi``, 0031_withdrawal_rules for
``cya_inv_withdrawal_bi``) and changed by exact, counted replacements; the added check is 0031's
``_in_flight`` with the creator and time added. Reversing restores that text. No data changes, and
no reverse guard is needed: a row valid under these rules is valid under the old ones.

Renumbering note: 0041 follows main's latest inventory migration (0040_disposition_rules, PR #683); first written as 0041 behind the queue, then 0039 after #682, then 0041 after #683.
If another inventory migration merges first, this file and its dependency are renumbered onto
the latest one at the final rebase.
"""

import importlib

from django.db import migrations

_types = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_rewrite = _types._rewrite


def _created_by_its_command(command, key, event_table, message):
    """0031's in-flight check for ``command`` naming NEW.id in its response ``key``, with the
    receipt's actor and recorded_at bound to the row's creator and creation time."""
    return _rewrite(
        _withdrawals._in_flight(
            "NEW.organization_id", key, "NEW.id", event_table, (command,), message
        ),
        [
            (
                f" AND NOT EXISTS (SELECT 1 FROM {event_table} e",
                " AND r.actor_user_id=NEW.created_by_id AND r.recorded_at=NEW.created_at\n"
                f" AND NOT EXISTS (SELECT 1 FROM {event_table} e",
            )
        ],
    )


PREVIOUS_RECEIPT_INSERT_TRIGGER = _types.RECEIPT_INSERT_TRIGGER
RECEIPT_INSERT_TRIGGER = _rewrite(
    PREVIOUS_RECEIPT_INSERT_TRIGGER,
    [
        (
            "'a new receipt needs an active receipt type';\nEND IF;\nEND",
            "'a new receipt needs an active receipt type';\nEND IF;\n"
            + _created_by_its_command(
                "INVENTORY_RECEIPT_CREATE",
                "receipt_id",
                "inventory_receipt_event",
                "a new receipt needs its create command",
            )
            + "END",
        )
    ],
)

# 0031 created the withdrawal insert trigger; no later migration rewrote it.
(PREVIOUS_WITHDRAWAL_INSERT_TRIGGER,) = [
    sql
    for sql in _withdrawals.SQL
    if isinstance(sql, str) and sql.startswith("CREATE TRIGGER `cya_inv_withdrawal_bi`")
]
WITHDRAWAL_INSERT_TRIGGER = _rewrite(
    PREVIOUS_WITHDRAWAL_INSERT_TRIGGER,
    [
        (
            "'a withdrawal starts as a draft'; END IF;\nEND",
            "'a withdrawal starts as a draft'; END IF;\n"
            + _created_by_its_command(
                "INVENTORY_WITHDRAWAL_CREATE",
                "withdrawal_id",
                "inventory_withdrawal_event",
                "a new withdrawal needs its create command",
            )
            + "END",
        )
    ],
)

RECEIPT_SQL = ["DROP TRIGGER `cya_inv_receipt_bi`", RECEIPT_INSERT_TRIGGER]
RECEIPT_REVERSE_SQL = ["DROP TRIGGER `cya_inv_receipt_bi`", PREVIOUS_RECEIPT_INSERT_TRIGGER]
WITHDRAWAL_SQL = ["DROP TRIGGER `cya_inv_withdrawal_bi`", WITHDRAWAL_INSERT_TRIGGER]
WITHDRAWAL_REVERSE_SQL = [
    "DROP TRIGGER `cya_inv_withdrawal_bi`",
    PREVIOUS_WITHDRAWAL_INSERT_TRIGGER,
]


class Migration(migrations.Migration):
    # Rebased onto the latest inventory migration when the PRs before it merge.
    dependencies = [("cya_inventory", "0040_disposition_rules")]
    operations = [
        migrations.RunSQL(sql=RECEIPT_SQL, reverse_sql=RECEIPT_REVERSE_SQL),
        migrations.RunSQL(sql=WITHDRAWAL_SQL, reverse_sql=WITHDRAWAL_REVERSE_SQL),
    ]
