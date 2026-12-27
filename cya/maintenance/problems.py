"""Links between maintenance work and problems of Ambulance checks (SPEC 19.0.0 MWK-7, #808).

A link changes neither the work nor the problem: the problem is corrected and verified as SPEC
§8.6 says. Without Ambulance checks there is nothing to link and nothing is shown.
"""

from django.db.models import Exists, OuterRef

from cya.authorization.backend import canonical_id
from cya.core.audit_commands import Plan
from cya.maintenance.access import has_group
from cya.maintenance.models import MaintenanceWorkProblemEvent, MaintenanceWorkVersion
from cya.maintenance.readings import hold_vehicle
from cya.maintenance.rules import _evidence, _snapshot
from cya.maintenance.vehicles import problems
from cya.maintenance.work import MaintenanceWork, WorkRefused, _command, current_work
from cya.routing.modules import VEHICLE_MAINTENANCE, module_is_subscribed

LINK = "MAINTENANCE_WORK_PROBLEM_LINK"
UNLINK = "MAINTENANCE_WORK_PROBLEM_UNLINK"


def _linked(organization_id, **only):
    """The newest event of every pair that is linked now."""
    newer = MaintenanceWorkProblemEvent.objects.filter(
        organization_id=organization_id,
        work_id=OuterRef("work_id"),
        problem_id=OuterRef("problem_id"),
        revision__gt=OuterRef("revision"),
    )
    return MaintenanceWorkProblemEvent.objects.filter(
        ~Exists(newer), organization_id=organization_id, event="LINKED", **only
    )


def problems_of(organization_id, work_id):
    """The problems linked to this work that may be shown, newest first."""
    ids = list(_linked(organization_id, work_id=work_id).values_list("problem_id", flat=True))
    return problems(organization_id, problem_ids=ids) if ids else []


def work_of_problem(user, problem_id):
    """The work linked to a problem, newest version of each, for a user who may see it."""
    organization_id = str(user.organization_id)
    if (
        not module_is_subscribed(VEHICLE_MAINTENANCE)
        or not has_group(user, VEHICLE_MAINTENANCE, "view")
        or not problems(organization_id, problem_ids=[problem_id])
    ):
        return []
    newer = MaintenanceWorkVersion.objects.filter(
        organization_id=organization_id,
        work_id=OuterRef("work_id"),
        revision__gt=OuterRef("revision"),
    )
    linked = _linked(organization_id, problem_id=problem_id).values("work_id")
    return list(
        MaintenanceWorkVersion.objects.filter(
            ~Exists(newer), organization_id=organization_id, work_id__in=linked
        ).order_by("-performed_at", "-work_id")
    )


def _change(command_type, code, *, linking, work_id, problem_id, context):
    organization_id = context["organization_id"]
    work_id, problem_id = str(canonical_id(work_id)), str(canonical_id(problem_id))

    def prepare(actor):
        work = MaintenanceWork.objects.filter(organization_id=organization_id, pk=work_id).first()
        if work is None:
            raise WorkRefused("WORK_NOT_FOUND")
        hold_vehicle(organization_id, work.vehicle_id)
        found = problems(organization_id, problem_ids=[problem_id])
        # One answer for a problem of another vehicle or agency, and for one that does not exist.
        if not found or found[0].vehicle_id != work.vehicle_id:
            raise WorkRefused("PROBLEM_NOT_FOUND", "problem")
        if linking and current_work(organization_id, work_id).event == "VOIDED":
            raise WorkRefused("WORK_VOIDED")
        last = (
            MaintenanceWorkProblemEvent.objects.filter(
                organization_id=organization_id, work_id=work_id, problem_id=problem_id
            )
            .order_by("-revision")
            .first()
        )
        if (last is not None and last.event == "LINKED") == linking:
            raise WorkRefused("NO_CHANGE", "problem")

        def apply(receipt, current):
            MaintenanceWorkProblemEvent.objects.create(
                work_id=work_id,
                problem_id=problem_id,
                revision=last.revision + 1 if last else 1,
                event="LINKED" if linking else "UNLINKED",
                **_evidence(receipt, current),
            )

        ids = {"work_id": work_id, "problem_id": problem_id}
        return Plan(
            response_body={"code": code, **ids},
            apply=apply,
            prior_snapshot=_snapshot({**ids, "linked": not linking}),
            new_snapshot=_snapshot({**ids, "linked": linking}),
        )

    return _command(command_type, {"work_id": work_id, "problem_id": problem_id}, prepare, context)


def link_problem(*, work_id, problem_id, **context):
    return _change(
        LINK,
        "PROBLEM_LINKED",
        linking=True,
        work_id=work_id,
        problem_id=problem_id,
        context=context,
    )


def unlink_problem(*, work_id, problem_id, **context):
    """Also for voided work, so that a wrong link can always be removed."""
    return _change(
        UNLINK,
        "PROBLEM_UNLINKED",
        linking=False,
        work_id=work_id,
        problem_id=problem_id,
        context=context,
    )
