"""Record a synthetic open property audit for tests the way its open command would (issue #616).

The database inserts a ``property_audit`` row only for the receipt of its open command, and each
audit's history starts with its event. A fixture that only needs an audit to exist (a page route,
the view-as registry, the isolation sweep) therefore appends a synthetic ``PROPERTY_AUDIT_OPEN``
receipt, the row (expecting nothing) and its ``OPENED`` event in the caller's transaction. Tests of
the commands themselves use ``cya.inventory.property_audits.open_audit``.
"""

from types import SimpleNamespace

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def record_audit(*, organization, user, **fields):
    """Open an empty property audit of ``organization`` by ``user`` (scope: the whole agency
    unless ``fields`` names one)."""
    from cya.inventory.models import PropertyAudit
    from cya.inventory.property_audits import _event

    audit_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type="PROPERTY_AUDIT_OPEN",
            request_digest="0" * 64,
            response_status=200,
            response_body={"audit_id": audit_id, "expected_count": 0},
            correlation_id=new_id(),
        )
        row = PropertyAudit.objects.create(
            id=audit_id,
            organization=organization,
            opened_by=user,
            opened_at=receipt.recorded_at,
            **fields,
        )
        _event(receipt, SimpleNamespace(user=user, roles=()), row, "OPENED", {"expected_count": 0})
    return row
