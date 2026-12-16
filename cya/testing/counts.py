"""Record a synthetic open count session for tests the way its open command would (issue #598).

The database inserts an ``inventory_count`` row only for the receipt of its open command, and
each count's history starts with its event. A fixture that only needs a session to exist (a page
route, the view-as registry, the isolation sweep) therefore appends a synthetic
``INVENTORY_COUNT_OPEN`` receipt, the row (with an empty worklist) and its ``OPENED`` event in the
caller's transaction. Tests of the commands themselves use ``cya.inventory.counts.open_count``.
"""

from types import SimpleNamespace

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def record_session(*, organization, user, location, **fields):
    """Open an empty count session of ``organization`` at ``location``, by ``user``."""
    from cya.inventory.counts import record_event
    from cya.inventory.models import InventoryCount

    count_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type="INVENTORY_COUNT_OPEN",
            request_digest="0" * 64,
            response_status=200,
            response_body={"count_id": count_id, "group_count": 0},
            correlation_id=new_id(),
        )
        row = InventoryCount.objects.create(
            id=count_id,
            organization=organization,
            kind="SESSION",
            status="OPEN",
            location=location,
            opened_by=user,
            opened_at=receipt.recorded_at,
            **fields,
        )
        record_event(receipt, SimpleNamespace(user=user, roles=()), row, "OPENED")
    return row
