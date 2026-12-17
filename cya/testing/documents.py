"""Record synthetic draft receipts and withdrawals for tests the way their create commands would
(issue #684).

The database inserts an ``inventory_receipt`` or ``inventory_withdrawal`` header only for the
receipt of its running create command, whose actor and recorded_at are the header's creator and
creation time (migration 0039_document_creator_rules). A fixture that only needs an empty draft to
exist therefore appends that receipt, the header and its ``CREATED`` event in the caller's
transaction, with no grants needed. Tests of the commands themselves use
``cya.inventory.receiving.create_receipt`` and ``cya.inventory.withdrawals.create_withdrawal``.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt

RECEIPT_CREATE = "INVENTORY_RECEIPT_CREATE"
WITHDRAWAL_CREATE = "INVENTORY_WITHDRAWAL_CREATE"


def create_command_in_flight(*, organization, user, command_type, response_body):
    """Append the receipt of a create command by ``user`` whose response is ``response_body``, as
    run_command does before the command writes its rows; the caller must be in a transaction."""
    return append_receipt(
        organization=organization,
        operation_id=new_id(),
        actor_user=user,
        command_type=command_type,
        request_digest="0" * 64,
        response_status=200,
        response_body=response_body,
        correlation_id=new_id(),
    )


def record_draft_receipt(*, organization, user, receipt_type_id, received_on, **fields):
    """One empty draft receipt of ``organization`` created by ``user`` (also its receiver unless
    ``receiver_id`` is given); returns it. ``fields`` are other header fields."""
    from cya.inventory import receiving
    from cya.inventory.models import InventoryReceipt, InventoryReceiptEvent

    receipt_id = new_id()
    fields.setdefault("source_type", "OTHER")
    fields.setdefault("source_text", "Synthetic donor")
    fields.setdefault("receiver_id", user.pk)
    with transaction.atomic():
        receipt = create_command_in_flight(
            organization=organization,
            user=user,
            command_type=RECEIPT_CREATE,
            response_body={"receipt_id": receipt_id},
        )
        row = InventoryReceipt.objects.create(
            id=receipt_id,
            organization=organization,
            receipt_type_id=receipt_type_id,
            received_on=received_on,
            created_by=user,
            created_at=receipt.recorded_at,
            **fields,
        )
        InventoryReceiptEvent.objects.create(
            organization=organization,
            receipt=row,
            command=receipt,
            actor_user=user,
            sequence=1,
            event_type="CREATED",
            snapshot=receiving.snapshot(row, [], costs=True),
            recorded_at=receipt.recorded_at,
        )
    return row


def record_draft_withdrawal(*, organization, user, destination="TRAINING", **fields):
    """One empty draft withdrawal of ``organization`` to ``destination`` created by ``user``;
    returns it. ``fields`` are other header fields."""
    from cya.inventory import withdrawals
    from cya.inventory.models import InventoryWithdrawal, InventoryWithdrawalEvent

    withdrawal_id = new_id()
    with transaction.atomic():
        receipt = create_command_in_flight(
            organization=organization,
            user=user,
            command_type=WITHDRAWAL_CREATE,
            response_body={"withdrawal_id": withdrawal_id},
        )
        row = InventoryWithdrawal.objects.create(
            id=withdrawal_id,
            organization=organization,
            destination=destination,
            created_by=user,
            created_at=receipt.recorded_at,
            **fields,
        )
        InventoryWithdrawalEvent.objects.create(
            organization=organization,
            withdrawal=row,
            command=receipt,
            actor_user=user,
            sequence=1,
            event_type="CREATED",
            snapshot=withdrawals.snapshot(row, []),
            recorded_at=receipt.recorded_at,
        )
    return row
