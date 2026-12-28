"""Links between maintenance work and problems (SPEC 22.0.0 MWK-7, issues #808 and #836).

A link changes neither the work nor the problem: the problem is corrected and verified as SPEC
§8.6 says. A vehicle's work links to that vehicle's problems. An asset's work links to that asset's
problems, and to problems on vehicles while the agency has Vehicle checks. What an asset's work
links to is hidden while equipment checks are closed (§2.1d).
"""

from django.db.models import Exists, OuterRef

from cya.authorization.backend import canonical_id
from cya.core.audit_commands import Plan
from cya.maintenance import asset_problems
from cya.maintenance.access import has_group
from cya.maintenance.check_gate import equipment_checks_open
from cya.maintenance.models import MaintenanceProblemLink
from cya.maintenance.readings import hold_vehicle
from cya.maintenance.rules import _evidence, _snapshot
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.maintenance.vehicles import problems
from cya.maintenance.work import (
    MaintenanceWork,
    WorkRefused,
    _command,
    _hold_subject,
    current_work,
    newest_versions,
)
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    VEHICLE_MAINTENANCE,
    module_is_subscribed,
)

LINK = "MAINTENANCE_WORK_PROBLEM_LINK"
UNLINK = "MAINTENANCE_WORK_PROBLEM_UNLINK"


def _linked(organization_id, **only):
    """The newest event of every pair that is linked now."""
    newer = MaintenanceProblemLink.objects.filter(
        organization_id=organization_id,
        work_id=OuterRef("work_id"),
        problem_id=OuterRef("problem_id"),
        revision__gt=OuterRef("revision"),
    )
    return MaintenanceProblemLink.objects.filter(
        ~Exists(newer), organization_id=organization_id, event="LINKED", **only
    )


def problems_of(organization_id, work_id):
    """The problems linked to this work that may be shown, newest first."""
    ids = list(_linked(organization_id, work_id=work_id).values_list("problem_id", flat=True))
    return problems(organization_id, problem_ids=ids) if ids else []


def problems_of_asset_work(user, work_id):
    """What an asset's work is linked to, for someone who may see it: (its asset's, vehicles')."""
    if not equipment_checks_open():
        return [], []
    organization_id = str(user.organization_id)
    ids = list(_linked(organization_id, work_id=work_id).values_list("problem_id", flat=True))
    if not ids:
        return [], []
    return (
        asset_problems.shown(user, problem_ids=ids),
        problems(organization_id, problem_ids=ids),
    )


def open_problems_for_asset_work(user, asset_id):
    """What an asset's work may be linked to now: (its asset's open problems, vehicles')."""
    if not equipment_checks_open():
        return [], []
    return (
        asset_problems.shown(user, asset_id=asset_id),
        problems(str(user.organization_id), every_vehicle=True),
    )


def _work_linked(organization_id, problem_id, scope):
    linked = _linked(organization_id, problem_id=problem_id).values("work_id")
    return list(
        scope.only(newest_versions(organization_id), "work__")
        .filter(work_id__in=linked)
        .order_by("-performed_at", "-work_id")
    )


def work_of_problem(user, problem_id):
    """The vehicle's work linked to a problem, newest version of each, for who may see it."""
    organization_id = str(user.organization_id)
    if (
        not module_is_subscribed(VEHICLE_MAINTENANCE)
        or not has_group(user, VEHICLE_MAINTENANCE, "view")
        or not problems(organization_id, problem_ids=[problem_id])
    ):
        return []
    return _work_linked(organization_id, problem_id, VEHICLE_SCOPE)


def asset_work_of_problem(user, problem_id):
    """The assets' work linked to a problem that the caller shows, for who may see that work."""
    if (
        not equipment_checks_open()
        or not module_is_subscribed(EQUIPMENT_MAINTENANCE)
        or not has_group(user, EQUIPMENT_MAINTENANCE, "view")
    ):
        return []
    return _work_linked(str(user.organization_id), problem_id, ASSET_SCOPE)


def _may_link(scope, user, organization_id, work, problem_id):
    found = problems(organization_id, problem_ids=[problem_id])
    if scope.kind == "vehicle":
        return bool(found) and found[0].vehicle_id == work.vehicle_id
    if not equipment_checks_open():
        return False
    if found:
        return True
    own = asset_problems.shown(user, problem_ids=[problem_id])
    return bool(own) and own[0]["asset_id"] == scope.of(work)


def _change(command_type, code, *, linking, work_id, problem_id, scope, context):
    organization_id = context["organization_id"]
    work_id, problem_id = str(canonical_id(work_id)), str(canonical_id(problem_id))

    def prepare(actor):
        works = MaintenanceWork.objects.filter(organization_id=organization_id, pk=work_id)
        work = scope.only(works).first()  # work of the other module does not exist here
        if work is None:
            raise WorkRefused("WORK_NOT_FOUND")
        if scope.kind == "vehicle":
            hold_vehicle(organization_id, work.vehicle_id)
        else:
            _hold_subject(scope, organization_id, scope.of(work))
        # One answer for a problem of another subject or agency, and for one that does not exist.
        if not _may_link(scope, actor.user, organization_id, work, problem_id):
            raise WorkRefused("PROBLEM_NOT_FOUND", "problem")
        if linking and current_work(organization_id, work_id).event == "VOIDED":
            raise WorkRefused("WORK_VOIDED")
        last = (
            MaintenanceProblemLink.objects.filter(
                organization_id=organization_id, work_id=work_id, problem_id=problem_id
            )
            .order_by("-revision")
            .first()
        )
        if (last is not None and last.event == "LINKED") == linking:
            raise WorkRefused("NO_CHANGE", "problem")

        def apply(receipt, current):
            MaintenanceProblemLink.objects.create(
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

    return _command(
        command_type, {"work_id": work_id, "problem_id": problem_id}, prepare, context, scope
    )


def link_problem(*, work_id, problem_id, scope=VEHICLE_SCOPE, **context):
    return _change(
        LINK,
        "PROBLEM_LINKED",
        linking=True,
        work_id=work_id,
        problem_id=problem_id,
        scope=scope,
        context=context,
    )


def unlink_problem(*, work_id, problem_id, scope=VEHICLE_SCOPE, **context):
    """Also for voided work, so that a wrong link can always be removed."""
    return _change(
        UNLINK,
        "PROBLEM_UNLINKED",
        linking=False,
        work_id=work_id,
        problem_id=problem_id,
        scope=scope,
        context=context,
    )
