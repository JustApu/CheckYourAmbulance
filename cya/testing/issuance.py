"""Record synthetic issuance policies for tests the way their commands would (issue #618).

A fixture that only needs an eligibility group and an issuance template to exist (a page route, the
view-as registry, the isolation sweep) appends the commands' receipts and rows in the caller's
transaction. Tests of the commands themselves use ``cya.inventory.entitlements``.
"""

from types import SimpleNamespace

from django.db import transaction

from cya.accounts.fields import new_id
from cya.core.audit_repository import append_receipt


def _receipt(organization, user, command_type, body):
    return append_receipt(
        organization=organization,
        operation_id=new_id(),
        actor_user=user,
        command_type=command_type,
        request_digest="0" * 64,
        response_status=200,
        response_body=body,
        correlation_id=new_id(),
    )


def record_policies(*, organization, user, name="Synthetic issue"):
    """An empty group and an empty template for it, by ``user``: ``(group, template)``."""
    from cya.inventory import entitlements
    from cya.inventory.models import EligibilityGroup, IssuanceTemplate

    actor = SimpleNamespace(user=user, roles=())
    group_id, template_id = new_id(), new_id()
    with transaction.atomic():
        receipt = _receipt(
            organization,
            user,
            entitlements.GROUP_SET,
            {"group_id": group_id, "version_id": group_id},
        )
        group = EligibilityGroup.objects.create(
            id=group_id, revision=1, name=name, **entitlements._signed(receipt, actor)
        )
        receipt = _receipt(
            organization,
            user,
            entitlements.TEMPLATE_SET,
            {"template_id": template_id, "version_id": template_id},
        )
        template = IssuanceTemplate.objects.create(
            id=template_id,
            revision=1,
            name=name,
            group=group,
            **entitlements._signed(receipt, actor),
        )
    return group, template
