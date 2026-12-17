"""Record a synthetic threshold for route/isolation tests the way its command would (issue #600).

The threshold tables admit inserts only through their commands, so this fixture appends the
command receipt, the identity and its first SET event in the caller's transaction. Tests of the
commands themselves use ``cya.inventory.thresholds.set_threshold``.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.authorization.persistence import current_custom_role_ids, current_role_codes
from cya.core.audit_repository import append_receipt


def record_threshold(
    *,
    organization,
    user,
    item,
    variant=None,
    scope="AGENCY",
    location=None,
    minimum=None,
    target=None,
    maximum=None,
    reason="Synthetic threshold",
):
    from cya.inventory import thresholds
    from cya.inventory.models import StockThreshold, StockThresholdEvent

    if minimum is None and target is None and maximum is None:
        minimum = 1
    threshold_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type="STOCK_THRESHOLD_SET",
            request_digest="0" * 64,
            response_status=200,
            response_body={"threshold_id": threshold_id, "revision": 1, "event_type": "SET"},
            correlation_id=new_id(),
        )
        row = StockThreshold.objects.create(
            id=threshold_id,
            organization=organization,
            scope=scope,
            location=location,
            item=item,
            variant=variant,
            command=receipt,
            actor_user=user,
            actor_roles_at_time=list(current_role_codes(user)),
            actor_custom_roles_at_time=sorted(current_custom_role_ids(user)),
            recorded_at=receipt.recorded_at,
        )
        event = StockThresholdEvent(
            organization=organization,
            threshold=row,
            command=receipt,
            actor_user=user,
            actor_roles_at_time=list(current_role_codes(user)),
            actor_custom_roles_at_time=sorted(current_custom_role_ids(user)),
            sequence=1,
            event_type="SET",
            minimum=minimum,
            target=target,
            maximum=maximum,
            reason=reason,
            recorded_at=receipt.recorded_at,
        )
        event.snapshot = thresholds.snapshot(row, event)
        event.save(force_insert=True)
    return row
