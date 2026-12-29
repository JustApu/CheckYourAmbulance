"""Contracts linked to work (SPEC 19.0.0 MCO-5, MCO-6; issue #813).

A link claims nothing and changes no cost. Making or undoing one needs *record work* and
*contracts* in the work's module; a contract that the user may not see is not mentioned.
"""

from zoneinfo import ZoneInfo

from django.db.models import Exists, OuterRef

from cya.authorization.backend import canonical_id
from cya.core.audit_commands import Plan
from cya.maintenance.access import has_group
from cya.maintenance.contracts import GROUP, ContractRefused, _views, contracts_in_force
from cya.maintenance.models import MaintenanceContractLink
from cya.maintenance.readings import GROUP as RECORD
from cya.maintenance.rules import _evidence, _run, _snapshot
from cya.maintenance.work import current_work

LINK = "MAINTENANCE_WORK_CONTRACT_LINK"
UNLINK = "MAINTENANCE_WORK_CONTRACT_UNLINK"


def contracts_of_work(user, scope, work_id):
    """The contracts linked to this work that the user may see in this module."""
    organization_id = str(user.organization_id)
    newer = MaintenanceContractLink.objects.filter(
        organization_id=organization_id,
        work_id=OuterRef("work_id"),
        contract_id=OuterRef("contract_id"),
        revision__gt=OuterRef("revision"),
    )
    linked = MaintenanceContractLink.objects.filter(
        ~Exists(newer),
        organization_id=organization_id,
        work_id=str(canonical_id(str(work_id))),
        event="LINKED",
    )
    ids = [str(contract_id) for contract_id in linked.values_list("contract_id", flat=True)]
    return tuple(sorted(_views(user, scope, ids), key=lambda view: view.name.casefold()))


def contracts_for_work(user, scope, version):
    """The contracts in force for the work's subject on the day it was done."""
    zone = ZoneInfo(user.organization.station_zone)
    day = version.performed_at.astimezone(zone).date()
    return contracts_in_force(user, scope, scope.of(version.work), day)


def _change(command_type, code, *, linking, scope, work_id, contract_id, context):
    organization_id = context["organization_id"]
    ids = {"work_id": str(canonical_id(work_id)), "contract_id": str(canonical_id(contract_id))}

    def prepare(actor):
        version = current_work(organization_id, ids["work_id"], scope)
        if version is None:
            raise ContractRefused("WORK_NOT_FOUND")
        if linking and version.event == "VOIDED":
            raise ContractRefused("WORK_VOIDED")
        found = (
            contracts_for_work(actor.user, scope, version)
            if linking
            else contracts_of_work(actor.user, scope, ids["work_id"])
        )
        if not has_group(actor.user, scope.module, GROUP) or ids["contract_id"] not in {
            view.id for view in found
        }:
            raise ContractRefused("CONTRACT_NOT_FOUND", "contract")
        last = (
            MaintenanceContractLink.objects.filter(organization_id=organization_id, **ids)
            .order_by("-revision")
            .first()
        )
        if (last is not None and last.event == "LINKED") == linking:
            raise ContractRefused("NO_CHANGE", "contract")

        def apply(receipt, current):
            MaintenanceContractLink.objects.create(
                **ids,
                revision=last.revision + 1 if last else 1,
                event="LINKED" if linking else "UNLINKED",
                **_evidence(receipt, current),
            )

        return Plan(
            response_body={"code": code, **ids},
            apply=apply,
            prior_snapshot=_snapshot({**ids, "linked": not linking}),
            new_snapshot=_snapshot({**ids, "linked": linking}),
        )

    # The agency's row is held, so neither the work, the contract nor a grant changes meanwhile.
    return _run(
        command_type,
        scope.module,
        {"scope": scope.key, **ids},
        prepare,
        agency_lock=True,
        context=context,
        group=RECORD,
    )


def link_contract(*, scope, work_id, contract_id, **context):
    return _change(
        LINK,
        "CONTRACT_LINKED",
        linking=True,
        scope=scope,
        work_id=work_id,
        contract_id=contract_id,
        context=context,
    )


def unlink_contract(*, scope, work_id, contract_id, **context):
    """Also for voided work, so that a wrong link can always be undone."""
    return _change(
        UNLINK,
        "CONTRACT_UNLINKED",
        linking=False,
        scope=scope,
        work_id=work_id,
        contract_id=contract_id,
        context=context,
    )
