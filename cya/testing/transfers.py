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


def dispatch_two_stage_transfer(*, organization, context, quantity=1):
    """A two-stage transfer of one synthetic consumable, dispatched through its commands (issue
    #592); returns the transfer, now in transit, whose ``transit_location`` the dispatch made.

    The database creates an in-transit location only inside a running dispatch of a two-stage
    draft (migration 0051_two_stage_transfer_rules), so tests that need one use this. It makes
    its own item and two ordinary locations of ``organization``, receives ``quantity`` at the
    source and dispatches it all. ``context`` gives the command context of a user who manages
    stock at the source. Module availability is not what such a test is about, so it is skipped.
    """
    from unittest import mock

    from cya.inventory import ledger, transfers
    from cya.inventory.models import (
        CatalogItem,
        InventoryTransfer,
        StockBalance,
        StorageLocation,
    )

    tag = new_id()[:8]
    item = CatalogItem.objects.create(
        organization=organization,
        internal_id=f"TRANSIT-{tag}",
        name=f"Synthetic transit item {tag}",
        base_unit="each",
        kind="INVENTORY",
        tracking_mode="CONSUMABLE",
        lot_policy="NOT_TRACKED",
        expiry_policy="NOT_TRACKED",
    )
    source, destination = (
        StorageLocation.objects.create(organization=organization, name=f"Synthetic {end} {tag}")
        for end in ("transfer source", "transfer destination")
    )
    with mock.patch("cya.routing.modules.available", return_value=True):
        ledger.post_transaction(
            transaction_type="RECEIPT",
            lines=[
                {
                    "item_id": str(item.pk),
                    "location_id": str(source.pk),
                    "quantity": quantity,
                    "lot": "",
                    "expiry": None,
                }
            ],
            **context(),
        )
        group = StockBalance.objects.get(item=item, location=source)
        transfer_id = transfers.create_transfer(
            header={
                "source_location_id": str(source.pk),
                "destination_location_id": str(destination.pk),
                "mode": "TWO_STAGE",
            },
            lines=[
                {
                    "item_id": str(item.pk),
                    "quantity": quantity,
                    "picks": [{"balance_id": str(group.pk), "quantity": quantity}],
                }
            ],
            **context(),
        ).body["transfer_id"]
        transfers.dispatch_transfer(
            transfer_id=transfer_id,
            revision=InventoryTransfer.objects.get(pk=transfer_id).revision,
            **context(),
        )
    return InventoryTransfer.objects.select_related("transit_location").get(pk=transfer_id)
