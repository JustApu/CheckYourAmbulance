"""Record a synthetic draft disposition for route tests the way its command would (issue #594).

Migration 0040 writes a disposition header only for the receipt of an
``INVENTORY_DISPOSITION_CREATE`` command that names it, so fixtures append that receipt and the
header's CREATED event in the caller's transaction, with no grants needed. Tests of the command
itself use ``cya.inventory.dispositions.create_disposition``.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.authorization.persistence import current_custom_role_ids, current_role_codes
from cya.core.audit_repository import append_receipt


def record_disposition(*, organization, user, reason, supplier=None, notes=""):
    """One empty DRAFT disposition in ``organization`` attributed to ``user``; returns it."""
    from cya.inventory import dispositions
    from cya.inventory.models import InventoryDisposition, InventoryDispositionEvent

    disposition_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type="INVENTORY_DISPOSITION_CREATE",
            request_digest="0" * 64,
            response_status=200,
            response_body={"disposition_id": disposition_id},
            correlation_id=new_id(),
        )
        row = InventoryDisposition.objects.create(
            id=disposition_id,
            organization=organization,
            reason=reason,
            supplier=supplier,
            notes=notes,
            created_by=user,
            created_at=receipt.recorded_at,
        )
        InventoryDispositionEvent.objects.create(
            organization=organization,
            disposition=row,
            command=receipt,
            actor_user=user,
            actor_roles_at_time=list(current_role_codes(user)),
            actor_custom_roles_at_time=sorted(current_custom_role_ids(user)),
            sequence=1,
            event_type="CREATED",
            snapshot=dispositions.snapshot(row, []),
            recorded_at=receipt.recorded_at,
        )
    return row
