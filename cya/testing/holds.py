"""Record a synthetic hold for route/isolation tests the way its command would (issue #595).

The hold tables admit inserts only through their commands, so these fixtures append the command
receipt and the hold's PLACED event in the caller's transaction. Tests of the commands themselves
use ``cya.inventory.holds.place_hold``.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.authorization.persistence import current_custom_role_ids, current_role_codes
from cya.core.audit_repository import append_receipt


def record_hold(
    *,
    organization,
    user,
    item,
    variant=None,
    target_kind="ITEM",
    scope="AGENCY",
    location=None,
    lot="",
    expiry=None,
    quantity=None,
    balance=None,
    reason="Synthetic hold",
):
    from cya.inventory import holds
    from cya.inventory.models import StockHold, StockHoldEvent

    hold_id = new_id()
    batch_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type="STOCK_HOLD_PLACE",
            request_digest="0" * 64,
            response_status=200,
            response_body={
                "hold_batch_id": batch_id,
                "hold_ids": [hold_id],
                "target_kind": target_kind,
                "scope": scope,
                "quantity": quantity,
            },
            correlation_id=new_id(),
        )
        row = StockHold.objects.create(
            id=hold_id,
            organization=organization,
            batch_id=batch_id,
            scope=scope,
            location=location,
            target_kind=target_kind,
            item=item,
            variant=variant,
            lot=lot,
            expiry=expiry,
            quantity=quantity,
            balance=balance,
            reason=reason,
            command=receipt,
            actor_user=user,
            actor_roles_at_time=list(current_role_codes(user)),
            actor_custom_roles_at_time=sorted(current_custom_role_ids(user)),
            recorded_at=receipt.recorded_at,
        )
        StockHoldEvent.objects.create(
            organization=organization,
            hold=row,
            command=receipt,
            actor_user=user,
            actor_roles_at_time=list(current_role_codes(user)),
            actor_custom_roles_at_time=sorted(current_custom_role_ids(user)),
            sequence=1,
            event_type="PLACED",
            quantity=quantity,
            reason=reason,
            snapshot=holds.snapshot(row),
            recorded_at=receipt.recorded_at,
        )
    return row
