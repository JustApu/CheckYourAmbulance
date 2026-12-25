"""Record a synthetic open property recovery for tests the way its command would (issue #615).

The database inserts a ``property_recovery`` row only while its command runs, with a line for each
thing the recipient has outstanding. A fixture that only needs one to exist (a page route, the
view-as registry, the isolation sweep) appends a synthetic ``PROPERTY_RECOVERY_START`` receipt and
those rows in the caller's transaction. Tests of the commands themselves use
``cya.inventory.recovery.start_recovery``.
"""

from types import SimpleNamespace

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def record_recovery(*, organization, user, recipient):
    """Start the recovery of ``recipient``, who has something outstanding, by ``user``."""
    from cya.inventory import recovery

    recovery_id = new_id()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=new_id(),
            actor_user=user,
            command_type=recovery.START,
            request_digest="0" * 64,
            response_status=200,
            response_body={"recovery_id": recovery_id, "recipient_id": str(recipient.pk)},
            correlation_id=new_id(),
        )
        return recovery._start(
            receipt,
            SimpleNamespace(user=user, roles=()),
            recipient,
            recovery.outstanding_assignments(organization.pk, recipient.pk),
            recovery_id=recovery_id,
        )
