"""Fixtures for audit-program tests (issue #608): definition-bound sealed kits on two vehicles."""

from uuid import uuid4

from django.db import transaction

from cya.core.audit_repository import append_receipt
from cya.kits.commands import add_kit_instance
from cya.kits.definitions import (
    create_kit_definition,
    publish_kit_definition_version,
    save_kit_definition_draft,
)
from cya.kits.sealable import designate_compartment_sealable, designate_kit_sealable
from cya.kits.tests.support import KitCase
from cya.seals.models import SealEvent


def append_synthetic_reseal(organization, actor, vehicle, *, kit_id=None, slot_id=None):
    """A RESEAL appended directly by a Supervisor, as if a full inspection and reseal happened
    now. Test fixtures only (also used by the view-as route coverage test)."""
    rows = SealEvent.objects.filter(organization=organization)
    rows = (
        rows.filter(kit_id=kit_id)
        if kit_id
        else rows.filter(vehicle=vehicle, compartment_slot_id=slot_id, kit__isnull=True)
    )
    tip = rows.order_by("-sequence").first()
    with transaction.atomic():
        receipt = append_receipt(
            organization=organization,
            operation_id=str(uuid4()),
            actor_user=actor,
            command_type="SEAL_RESEAL",
            request_digest="0" * 64,
            response_status=200,
            response_body={"code": "SYNTHETIC"},
            correlation_id=str(uuid4()),
        )
        return SealEvent.objects.create(
            organization=organization,
            vehicle=vehicle,
            kit_id=kit_id,
            compartment_slot_id=slot_id,
            sequence=tip.sequence + 1 if tip else 1,
            prior_event=tip,
            event_type="RESEAL",
            marking="synthetic-seal",
            no_expiration=True,
            command=receipt,
            recorded_at=receipt.recorded_at,
            actor_user=actor,
            actor_roles_at_time=["SUPERVISOR"],
        )


class AuditCase(KitCase):
    """A published kit definition; helpers add sealed kits and synthetic reseals."""

    def setUp(self):
        super().setUp()
        self.definition = create_kit_definition(
            key="audit-kit", label="Synthetic audit kit", **self.context()
        ).body["definition_id"]
        version = save_kit_definition_draft(
            definition_id=self.definition,
            contents=[
                {
                    "item_id": str(self.kit_item.pk),
                    "display_order": 1,
                    "kind": "QUANTITY",
                    "expected_quantity": 2,
                    "allowed_outcomes": ["PASSED", "FAILED"],
                }
            ],
            **self.context(),
        ).body["version_id"]
        publish_kit_definition_version(version_id=version, **self.context())

    def program_context(self, actor=None):
        return self.context(actor or self.supervisor)

    def defined_kit(self, label, vehicle=None, *, sealable=True, reserve=False):
        vehicle = vehicle or self.vehicle
        kit_id = add_kit_instance(
            label=label,
            vehicle_id=None if reserve else str(vehicle.pk),
            compartment_id=None if reserve else str(self.compartment_of(vehicle).pk),
            definition_id=self.definition,
            **self.context(self.supervisor),
        ).body["kit_id"]
        if sealable:
            designate_kit_sealable(kit_id=kit_id, sealable=True, **self.context(self.supervisor))
        return kit_id

    def sealable_cabinet(self, vehicle=None):
        vehicle = vehicle or self.vehicle
        designate_compartment_sealable(
            vehicle_id=str(vehicle.pk),
            compartment_id=str(self.compartment_of(vehicle).pk),
            sealable=True,
            **self.context(self.supervisor),
        )

    def synthetic_reseal(self, *, vehicle=None, kit_id=None, slot_id=None):
        """A RESEAL appended directly, as if a full inspection and reseal happened now."""
        return append_synthetic_reseal(
            self.org, self.supervisor, vehicle or self.vehicle, kit_id=kit_id, slot_id=slot_id
        )
