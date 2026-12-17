"""Record a synthetic property assignment for tests the way its assign command would (#613).

The database inserts a ``property_assignment`` row only while the receipt of its assign command
has no assignment event yet, and each assignment's history starts with its ``ASSIGNED`` event
(PROP-5). A fixture that only needs an assignment to exist therefore appends a synthetic
``PROPERTY_ASSIGNMENT_ASSIGN`` receipt, the row and its ``ASSIGNED`` event in the caller's
transaction. It records an indefinite assignment to a storage location, which changes nothing on
the asset, or with ``recipient`` to that recipient, who becomes the asset's custodian in the same
command (PROP-2), as the command does. Tests of the commands themselves use
``cya.inventory.assignment``.
"""

from types import SimpleNamespace

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def record_assignment(*, organization, user, asset, location=None, recipient=None):
    """Assign ``asset`` indefinitely to ``location`` or to ``recipient``, attributed to ``user``;
    return the row."""
    from cya.inventory import property as assets
    from cya.inventory.assignment import ASSIGN, _event
    from cya.inventory.models import PropertyAssignment

    if (location is None) == (recipient is None):
        raise ValueError("record_assignment takes a location or a recipient")
    actor = SimpleNamespace(user=user, roles=())

    assignment_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type=ASSIGN,
            request_digest="0" * 64,
            response_status=200,
            response_body={"assignment_id": assignment_id, "asset_id": str(asset.pk)},
            correlation_id=new_id(),
        )
        row = PropertyAssignment.objects.create(
            id=assignment_id,
            organization=organization,
            asset=asset,
            home_location_id=asset.home_location_id,
            assignee_kind="LOCATION" if recipient is None else "RECIPIENT",
            location=location,
            recipient=recipient,
            kind="INDEFINITE",
        )
        _event(
            receipt,
            actor,
            row,
            "ASSIGNED",
            kind="INDEFINITE",
            expected=None,
            overridden=False,
            prior=None,
            reason="",
        )
        if recipient is not None and asset.custodian_id != recipient.pk:
            asset.custodian = recipient
            assets._save(receipt, actor, asset, ["custodian"], "CUSTODY_CHANGED")
    return row
