"""Record a synthetic draft transfer for route tests the way its command would (issue #591).

The database inserts a transfer only for the receipt of a running ``INVENTORY_TRANSFER_CREATE``
command that names it, and that command writes the CREATED event last (migration
0038_transfer_rules). A fixture that only needs a draft to exist therefore appends that receipt,
the row and its event in the caller's transaction, with no grants needed. Tests of the command
itself use ``cya.inventory.transfers.create_transfer``.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def record_transfer(*, organization, user, source, destination):
    """One empty draft transfer from ``source`` to ``destination`` (two locations of
    ``organization``), created by ``user``; returns it."""
    from cya.inventory import transfers
    from cya.inventory.models import InventoryTransfer, InventoryTransferEvent

    transfer_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type="INVENTORY_TRANSFER_CREATE",
            request_digest="0" * 64,
            response_status=200,
            response_body={"transfer_id": transfer_id},
            correlation_id=new_id(),
        )
        row = InventoryTransfer.objects.create(
            id=transfer_id,
            organization=organization,
            source_location=source,
            destination_location=destination,
            created_by=user,
            created_at=receipt.recorded_at,
        )
        InventoryTransferEvent.objects.create(
            organization=organization,
            transfer=row,
            command=receipt,
            actor_user=user,
            sequence=1,
            event_type="CREATED",
            snapshot=transfers.snapshot(row, []),
            recorded_at=receipt.recorded_at,
        )
    return row
