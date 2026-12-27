"""Record a synthetic accountable asset for tests the way its create command would (issue #611).

The database inserts a ``property_asset`` row only for the receipt of its create command, and
each asset's history starts with its ``CREATED`` event (PROP-2). A fixture that only needs an
asset to exist therefore appends a synthetic ``PROPERTY_ASSET_CREATE`` receipt, the row and its
``CREATED`` event in the caller's transaction, instead of inserting the row alone. Tests of the command itself use
``cya.inventory.property.create_asset``.
"""

from types import SimpleNamespace

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def record_asset(*, organization, user, **fields):
    """Create one asset of ``organization`` attributed to ``user`` and return it."""
    from cya.inventory.models import PropertyAsset
    from cya.inventory.property import record_event

    item = fields.get("item")
    if "name" not in fields:
        fields["name"] = item.name if item is not None else fields.get("asset_tag", "Test asset")
    if "category" not in fields:
        fields["category"] = item.category if item is not None else ""
    if "place_kind" not in fields:
        fields["place_kind"] = "STORAGE" if fields.get("location") else "UNKNOWN"

    asset_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type=(
                "PROPERTY_ASSET_CREATE"
                if item is not None and fields.get("home_location") is not None
                else "EQUIPMENT_ASSET_CREATE"
            ),
            request_digest="0" * 64,
            response_status=200,
            response_body={"asset_id": asset_id},
            correlation_id=new_id(),
        )
        row = PropertyAsset.objects.create(id=asset_id, organization=organization, **fields)
        record_event(receipt, SimpleNamespace(user=user, roles=()), row, "CREATED")
    return row
