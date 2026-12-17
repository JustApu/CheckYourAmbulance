"""Record a synthetic posted return for route tests the way its command would (issue #593).

The database writes a return, its RETURN ledger transaction, its lines and its POSTED event only
for the receipt of an ``INVENTORY_RETURN_POST`` command that names them (migration
0036_return_rules). A fixture that only needs a return to exist therefore appends that receipt
and the rows in the caller's transaction, with no grants needed. Tests of the command itself use
``cya.inventory.returns.post_return``.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def record_return(*, organization, user, item, location, quantity=1):
    """One unlinked return of ``quantity`` base units of a consumable ``item`` (no lot or expiry
    tracked) into ``location`` from training, attributed to ``user``; returns it."""
    from cya.inventory import costs, ledger, returns
    from cya.inventory.models import (
        InventoryReturn,
        InventoryReturnEvent,
        InventoryReturnLine,
        LedgerLine,
        LedgerTransaction,
        StockBalance,
    )

    return_id, transaction_id = new_id(), new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type=returns.COMMAND,
            request_digest="0" * 64,
            response_status=200,
            response_body={"return_id": return_id, "transaction_id": transaction_id},
            correlation_id=new_id(),
        )
        at = receipt.recorded_at
        key = ledger.group_key(
            item_id=item.pk, variant_id=None, location_id=location.pk, lot="", expiry=None
        )
        balance = StockBalance.objects.filter(
            organization=organization, group_key=key
        ).first() or StockBalance.objects.create(
            organization=organization, item=item, location=location, group_key=key
        )
        ledger_line = LedgerLine.objects.create(
            organization=organization,
            ledger_transaction_id=transaction_id,
            line_number=1,
            balance=balance,
            item=item,
            location=location,
            base_quantity=quantity,
            quantity=quantity,
            unit=item.base_unit,
            base_per_unit=1,
            effective_at=at,
        )
        LedgerTransaction.objects.create(
            id=transaction_id,
            organization=organization,
            transaction_type="RETURN",
            effective_at=at,
            recorded_at=at,
            command=receipt,
            actor_user=user,
            line_count=1,
        )
        costs.record_layers("RETURN", [(ledger_line, None)])
        row = InventoryReturn.objects.create(
            id=return_id,
            organization=organization,
            source="TRAINING",
            posted_transaction_id=transaction_id,
            posted_by=user,
            posted_at=at,
        )
        line = InventoryReturnLine.objects.create(
            organization=organization,
            inventory_return=row,
            line_number=1,
            item=item,
            quantity=quantity,
            base_quantity=quantity,
            location=location,
            ledger_line=ledger_line,
        )
        InventoryReturnEvent.objects.create(
            organization=organization,
            inventory_return=row,
            command=receipt,
            actor_user=user,
            sequence=1,
            event_type="POSTED",
            snapshot=returns.snapshot(row, [line]),
            recorded_at=at,
        )
    return row
