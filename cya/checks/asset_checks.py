"""Record, correct and invalidate a check of an asset (SPEC EQC-1 to EQC-11, MAZ-6; issue #837).

Beside ``commands``, which does the same for a vehicle's item with its kits, seals, paper entry and
obligations. None of those exist for an asset (EQC-1). Both share the correction chain, the plan of
a verification and what a check does to problems.

The server judges the result by the version that the session shows, or by the version in force
(EQC-3). The commands lock the asset first, then the problems, and take the instant of the check
only then. A check counts for the due time that is open (issue #838). Nothing here is shown (#840).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from zoneinfo import ZoneInfo

from django.db.models import Exists, F, OuterRef, Subquery, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from cya.accounts.fields import new_id, new_ordered_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import digest
from cya.checks.asset_links import link_for, linked_obligation, open_obligation, persist_link
from cya.checks.commands import (
    COMMAND_TYPE,
    CORRECTION_COMMAND_TYPE,
    INVALIDATION_ACTION,
    INVALIDATION_COMMAND_TYPE,
    PURPOSES,
    CheckError,
    SelfInvalidationForbidden,
    _chain_invalidated,
    _chain_tip,
    _explanation,
    _id,
    _malformed,
    _measurement,
    _observed,
    _operation_id,
    _optional_id,
    _planned,
    _quantity,
    _verification_body,
    _verification_plan,
    session_closed,
)
from cya.checks.conflicts import CheckConflict
from cya.checks.models import CheckEvent, CheckRecord
from cya.conditions import check_effects as completion_effects
from cya.core.audit_commands import CommandDenied, Plan, run_command
from cya.deficiencies import effects as deficiency_effects
from cya.deficiencies import service as deficiency_service
from cya.deficiencies import subjects
from cya.deficiencies.commands import REPORT_ACTION, _authorizer
from cya.deficiencies.models import DeficiencyEvent, DeficiencyProjection
from cya.deficiencies.service import AssetScopeRow, DeficiencyError
from cya.deficiencies.transitions import PENDING_VERIFICATION
from cya.inspections.models import InspectionSession, SessionParticipant
from cya.inspections.projections import current_state, rebuild_session_projection
from cya.obligations.asset_obligations import keep_up_to_date

PASSED, FAILED, UNABLE = "PASSED", "FAILED", "UNABLE_TO_INSPECT"
RESULTS = (PASSED, FAILED, UNABLE)
PLACE = ("place_kind", "place_location_id", "place_vehicle_id", "place_name")


@dataclass(frozen=True)
class Result:
    """What a person found: the outcome they stated, if any, and the value they read, if any."""

    outcome: str | None = None
    quantity: int | None = None
    measurement: tuple[Decimal, str] | None = None
    observed_date: date | None = None

    @property
    def columns(self):
        value, unit = self.measurement or (None, None)
        return {
            "outcome": self.outcome,
            "quantity": self.quantity,
            "measurement_value": value,
            "measurement_unit": unit,
            "observed_date": self.observed_date,
        }

    @property
    def values(self):
        return (self.quantity, self.measurement, self.observed_date)


def _result(outcome, quantity, measurement, observed_date):
    if outcome is not None and outcome not in RESULTS:
        raise CheckError(
            "INVALID_OUTCOME", f"outcome must be one of {list(RESULTS)}", path="outcome"
        )
    if observed_date is not None:
        try:
            if not isinstance(observed_date, str):
                raise ValueError
            found = date.fromisoformat(observed_date)
            # It also reads forms such as 20300615 and 2030-W24-6.
            if found.isoformat() != observed_date:
                raise ValueError
            observed_date = found
        except ValueError:
            raise CheckError(
                "INVALID_OBSERVATION", "the date must be YYYY-MM-DD", path="observed_date"
            ) from None
    return Result(outcome, _quantity(quantity), _measurement(measurement), observed_date)


def judge(item, result, day):
    """The outcome of this result for the item (EQC-3); ``day`` is the agency's day of the check.

    A stated outcome that the value contradicts is refused, never changed. Without limits a
    measurement cannot be judged, so the person says. A date that is missing or cannot be read is
    Failed, and the person says so.
    """
    stated = result.outcome
    given = [value is not None for value in result.values]
    if stated == UNABLE or item.kind == "condition":
        if any(given):
            raise CheckError(
                "INVALID_OBSERVATION", "no value is recorded for this result", path="outcome"
            )
        derived = None
    elif item.kind == "count":
        _only(given, 0, "quantity", "this item needs a count")
        derived = PASSED if result.quantity == item.expected_count else FAILED
    elif item.kind == "measurement":
        _only(given, 1, "measurement", "this item needs a measurement")
        value, unit = result.measurement
        if unit != item.measurement_unit:
            raise CheckError(
                "INVALID_OBSERVATION", "the unit is not the unit of the item", path="measurement"
            )
        low, high = item.measurement_min, item.measurement_max
        if low is None and high is None:
            derived = None
        else:
            outside = (low is not None and value < low) or (high is not None and value > high)
            derived = FAILED if outside else PASSED
    elif stated == FAILED and not any(given):
        return FAILED
    else:
        _only(given, 2, "observed_date", "this item needs a date")
        derived = FAILED if day > result.observed_date else PASSED
    if derived is None:
        if stated is None:
            raise CheckError(
                "INVALID_OUTCOME", "the outcome is required for this item", path="outcome"
            )
        return stated
    if stated not in (None, derived):
        raise CheckError(
            "INVALID_OUTCOME", "the outcome does not fit the value recorded", path="outcome"
        )
    return derived


def _only(given, index, path, message):
    if [place for place, present in enumerate(given) if present] != [index]:
        raise CheckError("INVALID_OBSERVATION", message, path=path)


def _day(actor, instant):
    return instant.astimezone(ZoneInfo(actor.user.organization.station_zone)).date()


def _needs_reason(outcome, explanation):
    if outcome == UNABLE and explanation is None:
        raise CheckError(
            "EXPLANATION_REQUIRED", "Unable to Inspect requires a reason", path="explanation"
        )


def _checks(organization_id):
    return CheckRecord.all_subjects.filter(organization_id=organization_id, asset_id__isnull=False)


def _standing(organization_id):
    """The checks of assets that stand: the last of each chain that is not invalidated."""
    return (
        _checks(organization_id)
        .exclude(Exists(CheckRecord.all_subjects.filter(predecessor_check_id=OuterRef("pk"))))
        .exclude(_invalidated(OuterRef("root_check_id")))
    )


def _invalidated(root_id):
    return Exists(CheckEvent.objects.filter(root_check_id=root_id, event_type="INVALIDATION"))


def _effective(organization_id, asset_id):
    """The checks of one asset that stand."""
    return _standing(organization_id).filter(asset_id=asset_id).select_related("actor_user")


def last_checked_at(organization_id):
    """When each item was last checked, for a queryset with ``asset_id`` and ``item_id`` (EQC-16).

    The time at which the check was made: a correction does not make an item look freshly checked.
    Unable to Inspect and an invalidated check do not count. Each item is one short read from its
    newest check down, so years of history do not make a list of many assets slow.
    """
    made = (
        _checks(organization_id)
        .filter(
            Exists(
                _standing(organization_id).filter(
                    root_check_id=OuterRef("pk"), outcome__in=(PASSED, FAILED)
                )
            ),
            asset_id=OuterRef("asset_id"),
            asset_item_id=OuterRef("item_id"),
            predecessor_check__isnull=True,
        )
        .order_by("-recorded_at", "-id")
    )
    return Subquery(made.values("recorded_at")[:1])


def newest_outcome(organization_id):
    """The outcome of each item's newest effective check, for the same querysets (§19.4)."""
    newest = (
        _standing(organization_id)
        .filter(asset_id=OuterRef("asset_id"), asset_item_id=OuterRef("item_id"))
        .order_by("-recorded_at", "-id")
    )
    return Subquery(newest.values("outcome")[:1])


def date_in_use(organization_id):
    """The date from each item's newest effective check that has one, for the same querysets (EQC-15)."""
    dated = (
        _standing(organization_id)
        .filter(
            asset_id=OuterRef("asset_id"),
            asset_item_id=OuterRef("item_id"),
            observed_date__isnull=False,
        )
        .order_by("-recorded_at", "-id")
    )
    return Subquery(dated.values("observed_date")[:1])


def newest_checks(organization_id, asset_id):
    """{item id: its newest effective check}, whatever version it was judged by (EQC-5).

    An authoritative read of committed rows, for a page that has checked who asks. Its check ids
    are what a new check names as the one that was shown (``basis_check_id``).
    """
    rows = (
        _effective(organization_id, asset_id)
        .annotate(
            newest=Window(
                RowNumber(),
                partition_by=[F("asset_item_id")],
                order_by=[F("recorded_at").desc(), F("id").desc()],
            )
        )
        .filter(newest=1)
    )
    return {str(row.asset_item_id): row for row in rows}


def _refuse_conflict(organization_id, asset_id, item_id, *, actor, shown, now):
    """Warn when someone else checked the item after the check the person saw (CON-3, EQC-7).

    ``shown`` holds the ids of the check on the page and of the one the person chose to pass.
    """
    newest = (
        _effective(organization_id, asset_id)
        .filter(asset_item_id=item_id)
        .order_by("-recorded_at", "-id")
        .first()
    )
    if newest is None or newest.actor_user_id == actor.user.pk or str(newest.pk) in shown:
        return
    # While a due time is open, a check from before its window says nothing about it.
    due = open_obligation(organization_id, asset_id, item_id, now)
    if due is not None and newest.recorded_at < due.early_at:
        return
    raise CheckConflict(newest, None)


def _earlier_check(organization_id, asset_id, item_id, check_id, path):
    if check_id is None:
        return
    row = _checks(organization_id).filter(pk=check_id).first()
    if row is None:
        raise CheckError("NOT_FOUND", "check was not found", status=404, path=path)
    if (str(row.asset_id), str(row.asset_item_id)) != (asset_id, item_id):
        raise CheckError("INVALID_LINK", "the check is not a check of this item", path=path)


def _session(organization_id, session_id, *, actor, asset_id, version_id, now):
    session = InspectionSession.all_subjects.filter(
        organization_id=organization_id, pk=session_id, asset_id__isnull=False
    ).first()
    if (
        session is None
        or not SessionParticipant.objects.filter(session=session, user=actor.user).exists()
    ):
        raise CheckError("NOT_FOUND", "session was not found", status=404, path="session_id")
    if (str(session.asset_id), str(session.equipment_version_id)) != (asset_id, version_id):
        raise CheckError(
            "SESSION_MISMATCH",
            "the session is for another asset or checklist version",
            path="session_id",
        )
    session_closed(current_state(session), now)
    return session


def _run(build, *, subject, command_type, request, authorize, **context):
    actor_id = context.pop("actor_id")
    canonical_id(actor_id)
    return run_command(
        command_type=command_type,
        request_digest=digest(request),
        authorize=authorize,
        prepare=subjects.owned(build, subject),
        **context,
    )


def _stamp(receipt, current, organization_id):
    return {"organization_id": organization_id, **deficiency_service.stamp(receipt, current)}


def _audited(body, apply, organization_id, values, now=None):
    return Plan(
        response_body=body,
        apply=apply,
        response_status=201,
        target_type="ORGANIZATION",
        target_id=organization_id,
        new_snapshot={"schema_version": 1, "values": values},
        recorded_at=now,
    )


def _wanted_problem(selection, purpose, verified_id, outcome):
    """The problem a Failed or Unable to Inspect check supports (EQC-11, DEF-3)."""
    if verified_id is not None:
        if outcome == UNABLE:
            raise CheckError(
                "INVALID_OUTCOME", "a verification check is Passed or Failed", path="outcome"
            )
        if outcome == FAILED:
            if selection not in (None, ("existing", verified_id)):
                raise CheckError(
                    "DEFICIENCY_SELECTION_CONFLICT",
                    "a failed verification adds evidence only to the problem it verifies",
                    path="deficiency",
                )
            return ("existing", verified_id)
    if outcome == PASSED and selection is not None:
        raise CheckError(
            "DEFICIENCY_NOT_ALLOWED",
            "only a Failed or Unable to Inspect check takes a problem",
            path="deficiency",
        )
    if outcome != PASSED and selection is None:
        raise CheckError(
            "DEFICIENCY_REQUIRED",
            "a Failed or Unable to Inspect check names its problem",
            path="deficiency",
        )
    return selection


def _open_problem(organization_id, asset_id, problem_id):
    path = "deficiency.existing_id"
    projection = deficiency_service.lock_deficiencies(
        organization_id, [problem_id], all_subjects=True
    )[problem_id]
    if subjects.asset_of(organization_id, problem_id) != asset_id:
        raise DeficiencyError(
            "DEFICIENCY_ASSET_MISMATCH", "the problem is about something else", path=path
        )
    deficiency_service.require_active(projection)


def record_asset_check(
    *,
    asset_id,
    item_id,
    equipment_version_id,
    outcome=None,
    quantity=None,
    measurement=None,
    observed_date=None,
    explanation=None,
    client_observed_at=None,
    session_id=None,
    basis_check_id=None,
    acknowledges_check_id=None,
    deficiency=None,
    purpose="ROUTINE",
    verification_for_deficiency_id=None,
    organization_id,
    operation_id,
    **context,
):
    """Record one person's check of one item, at any time, in a session or not (EQC-7).

    outcome may be left out where the value decides it. A Failed or Unable to Inspect check names
    an open problem of this asset or reports a new one, in the same transaction. Refused for a
    retired asset, an ended checklist, and a version that is neither the session's nor in force.
    Idempotent on operation_id. CheckConflict is the warning about someone else's newer check.
    """
    canonical_id(organization_id)
    _operation_id(operation_id)
    asset_id, item_id = _id(asset_id, "asset_id"), _id(item_id, "item_id")
    version_id = _id(equipment_version_id, "equipment_version_id")
    found = _result(outcome, quantity, measurement, observed_date)
    explanation = _explanation(explanation)
    client_observed_at = _observed(client_observed_at)
    session_id = _optional_id(session_id, "session_id")
    basis_check_id = _optional_id(basis_check_id, "basis_check_id")
    acknowledges_check_id = _optional_id(acknowledges_check_id, "acknowledges_check_id")
    verified_id = _optional_id(verification_for_deficiency_id, "verification_for_deficiency_id")
    if purpose not in PURPOSES:
        raise _malformed("purpose", f"purpose must be one of {list(PURPOSES)}")
    if (purpose == "VERIFICATION") != (verified_id is not None):
        raise _malformed(
            "verification_for_deficiency_id", "a verification check, and no other, names a problem"
        )
    try:
        selection = deficiency_service.check_selection(deficiency)
    except DeficiencyError as error:
        raise CheckError(error.code, str(error), status=error.status, path=error.path) from None
    request = {
        "asset_id": asset_id,
        "item_id": item_id,
        "equipment_version_id": version_id,
        "outcome": outcome,
        "quantity": quantity,
        "measurement": measurement,
        "observed_date": observed_date,
        "explanation": explanation,
        "client_observed_at": client_observed_at.isoformat() if client_observed_at else None,
        "session_id": session_id,
        "basis_check_id": basis_check_id,
        "acknowledges_check_id": acknowledges_check_id,
        "deficiency": deficiency,
        "purpose": purpose,
        "verification_for_deficiency_id": verified_id,
    }

    def build(actor):
        in_use = subjects.lock_asset(organization_id, asset_id)
        if in_use is None:
            raise CheckError("NOT_FOUND", "asset was not found", status=404, path="asset_id")
        if not in_use:
            raise CheckError("ASSET_RETIRED", "the asset is retired", path="asset_id")
        try:
            return prepared(actor)
        except DeficiencyError as error:
            raise CheckError(error.code, str(error), status=error.status, path=error.path) from None

    def prepared(actor):
        now = timezone.now()
        held = subjects.checklist_in_force(organization_id, asset_id, now)
        if held is None:
            raise CheckError(
                "NO_CHECKLIST", "the asset has no checklist in use", path="equipment_version_id"
            )
        session = None
        if session_id is not None:
            session = _session(
                organization_id,
                session_id,
                actor=actor,
                asset_id=asset_id,
                version_id=version_id,
                now=now,
            )
            if str(session.equipment_checklist_id) != held[0]:
                raise CheckError(
                    "CHECKLIST_ENDED", "the checklist of this session has ended", path="session_id"
                )
        elif version_id != held[1]:
            raise CheckError(
                "CHECKLIST_CHANGED",
                "the checklist changed; refresh and check again",
                status=409,
                path="equipment_version_id",
            )
        item = subjects.pinned_item(organization_id, version_id, item_id)
        if item is None:
            raise CheckError(
                "ITEM_NOT_IN_CHECKLIST", "the item is not in this version", path="item_id"
            )
        for path, check_id in (
            ("basis_check_id", basis_check_id),
            ("acknowledges_check_id", acknowledges_check_id),
        ):
            _earlier_check(organization_id, asset_id, item_id, check_id, path)
        _refuse_conflict(
            organization_id,
            asset_id,
            item_id,
            actor=actor,
            shown=(basis_check_id, acknowledges_check_id),
            now=now,
        )
        # The problems are locked before the instant is taken, so that a check which waited for a
        # correction is never dated before it, and is judged by the day it is dated.
        named = {verified_id, selection[1] if selection and selection[0] == "existing" else None}
        deficiency_service.lock_deficiencies(
            organization_id, sorted(named - {None}), all_subjects=True
        )
        now = timezone.now()
        if session is not None:
            session_closed(current_state(session), now)
        outcome = judge(item, found, _day(actor, now))
        _needs_reason(outcome, explanation)
        problem = _wanted_problem(selection, purpose, verified_id, outcome)
        category = severity = verification = None
        if verified_id is not None:
            verification = _verification_plan(
                organization_id,
                {
                    "asset_id": asset_id,
                    "item_id": item_id,
                    "outcome": outcome,
                    "verification_for_deficiency_id": verified_id,
                },
                None,
                now=now,
            )
        elif problem is not None and problem[0] == "existing":
            _open_problem(organization_id, asset_id, problem[1])
        elif problem is not None:
            category = deficiency_service.resolve_category(
                organization_id, problem[1]["category_id"], now
            )
            severity = deficiency_service.resolve_severity_level(
                organization_id, problem[1]["severity"], now, path="deficiency.create.severity"
            )
        place = subjects.recorded_place(organization_id, asset_id)
        obligation_id = link_for(organization_id, asset_id, item_id, now)
        check_id = new_ordered_id()
        reported_event_id = new_id() if category is not None else None
        problem_id = None
        if problem is not None:
            problem_id = problem[1] if problem[0] == "existing" else new_id()

        def apply(receipt, current):
            stamp = _stamp(receipt, current, organization_id)
            CheckRecord.all_subjects.create(
                id=check_id,
                root_check_id=check_id,
                operation_id=operation_id,
                asset_id=asset_id,
                asset_item_id=item_id,
                asset_item_version_id=version_id,
                session=session,
                basis_check_id=basis_check_id,
                acknowledges_check_id=acknowledges_check_id,
                explanation=explanation,
                client_observed_at=client_observed_at,
                purpose=purpose,
                verification_for_deficiency_id=verified_id,
                verification_scope_revision=verification.revision if verification else None,
                **{**found.columns, "outcome": outcome},
                **place,
                **stamp,
            )
            persist_link(check_id, obligation_id, stamp)
            if category is not None:
                pinned = AssetScopeRow(item_id, asset_id, version_id)
                deficiency_service.insert_deficiency(
                    receipt,
                    current,
                    organization_id=organization_id,
                    deficiency_id=problem_id,
                    event_id=reported_event_id,
                    operation_id=operation_id,
                    vehicle_id=None,
                    category=category,
                    severity=severity,
                    fields=problem[1],
                    affected=[pinned],
                    asset_id=asset_id,
                    asset_item=pinned,
                )
            if problem is not None:
                deficiency_service.add_check_evidence(
                    receipt,
                    current,
                    organization_id=organization_id,
                    deficiency_id=problem_id,
                    check_id=check_id,
                )
            if verification is not None and verification.event_type is not None:
                _add_verification_event(verification, check_id, receipt, current, stamp)
            if session is not None:
                rebuild_session_projection(session)  # the check is activity (SES-2)
            from cya.live_updates.publish import publish_asset_update

            publish_asset_update(
                organization_id=str(organization_id),
                asset_id=asset_id,
                event_id=check_id,
                kind="check.recorded",
            )

        event_ids = [reported_event_id] if reported_event_id else []
        body = {
            "code": "CHECK_RECORDED",
            "check_id": check_id,
            "outcome": outcome,
            "obligation_id": obligation_id,
            "deficiency_ids": [problem_id] if problem_id else [],
            "event_ids": event_ids,
        }
        # No explanation, value or place in the audit snapshot: the check row holds them.
        values = {
            "check_id": check_id,
            "asset_id": asset_id,
            "item_id": item_id,
            "equipment_version_id": version_id,
            "outcome": outcome,
            "outcome_source": "DERIVED" if found.outcome is None else "STATED",
            "purpose": purpose,
            "deficiency_ids": body["deficiency_ids"],
            "deficiency_created": category is not None,
        }
        if verification is not None:
            body["verification"] = _verification_body(verification)
            if verification.event_id:
                event_ids.append(verification.event_id)
            values |= {
                "verification_for_deficiency_id": verified_id,
                "verification_counts": verification.counts,
                "verification_event_id": verification.event_id,
            }
        return _audited(body, apply, organization_id, values, now)

    # So that a late job never makes a check miss the due time it is made for.
    keep_up_to_date(organization_id, asset_id)
    creates = selection is not None and selection[0] == "create"
    return _run(
        build,
        subject=asset_id,
        command_type=COMMAND_TYPE,
        request=request,
        authorize=_authorizer(
            organization_id,
            context["actor_id"],
            "record_check" if session_id else "record_independent_check",
            *((REPORT_ACTION,) if creates else ()),
            asset_id=asset_id,
        ),
        organization_id=organization_id,
        operation_id=operation_id,
        **context,
    )


def _add_verification_event(plan, check_id, receipt, current, stamp):
    """A verification that settles the problem closes it or returns it to work (VER-4, VER-5)."""
    organization_id = stamp["organization_id"]
    event = DeficiencyEvent.objects.create(
        id=plan.event_id,
        deficiency_id=plan.deficiency_id,
        sequence=plan.last.sequence + 1,
        predecessor_event=plan.last,
        event_type=plan.event_type,
        from_status=PENDING_VERIFICATION,
        to_status=plan.to_status,
        verification_check_id=check_id,
        suspensions_ended=plan.suspensions_ended,
        **stamp,
    )
    deficiency_service.end_suspensions(
        receipt, current, organization_id=organization_id, event=event
    )
    DeficiencyProjection.all_subjects.filter(
        organization_id=organization_id, deficiency_id=plan.deficiency_id
    ).update(status=plan.to_status, last_applied_event=event)


def _root(organization_id, check_id):
    """The first check of the chain, with its asset locked; the chain cannot change after that."""
    row = _checks(organization_id).filter(pk=check_id).first()
    if row is None:
        raise CheckError("NOT_FOUND", "check was not found", status=404, path="check_id")
    if subjects.lock_asset(organization_id, str(row.asset_id)) is None:
        raise CheckError("CONFIGURATION_UNAVAILABLE", "the asset is unavailable", status=503)
    return _checks(organization_id).get(pk=row.root_check_id)


def correct_asset_check(
    *,
    check_id,
    expected_tip_check_id,
    outcome=None,
    quantity=None,
    measurement=None,
    observed_date=None,
    explanation=None,
    organization_id,
    operation_id,
    **context,
):
    """The author corrects what they recorded (COR-1 to COR-4, MAZ-6).

    What is left out stays as it was. The result is judged by the version of the first check and
    by the day of that check (EQC-3). As for a vehicle, a correction makes a check Passed, or turns
    Unable to Inspect into Failed; a verification's Pass may be withdrawn. It stays possible after
    the item was removed, the checklist ended or the asset was retired (EQC-5, EQC-13).
    """
    canonical_id(organization_id)
    _operation_id(operation_id)
    check_id = _id(check_id, "check_id")
    expected_tip_check_id = _id(expected_tip_check_id, "expected_tip_check_id")
    given = _result(outcome, quantity, measurement, observed_date)
    explanation = _explanation(explanation)

    def build(actor):
        root = _root(organization_id, check_id)
        if root.actor_user_id != actor.user.pk:
            raise CheckError("AUTHOR_REQUIRED", "only the check author may correct it", status=403)
        now = timezone.now()
        if root.session_id is not None:
            session_closed(current_state(root.session), now)
        if _chain_invalidated(root):
            raise CheckError(
                "CHAIN_INVALIDATED", "an invalidated check cannot be corrected", status=409
            )
        tip = _chain_tip(root)
        if str(tip.pk) != expected_tip_check_id:
            raise CheckError("CHAIN_CHANGED", "the check chain changed", status=409)
        item = subjects.pinned_item(organization_id, root.asset_item_version_id, root.asset_item_id)
        if item is None:
            raise CheckError("CONFIGURATION_UNAVAILABLE", "the item is unavailable", status=503)
        result = _corrected(item, tip, given)
        reason = explanation if explanation is not None else tip.explanation
        new_outcome = judge(item, result, _day(actor, root.recorded_at))
        _needs_reason(new_outcome, reason)
        verifies = root.purpose == "VERIFICATION"
        if verifies:
            allowed = tip.outcome == PASSED and new_outcome in (FAILED, UNABLE)
        else:
            allowed = new_outcome == PASSED or (tip.outcome == UNABLE and new_outcome == FAILED)
        if not allowed:
            raise CheckError(
                "NOT_YET_SUPPORTED", "a correction cannot make this change", path="outcome"
            )
        effects = []
        if verifies:
            effects = _planned(
                deficiency_effects.plan_verification_correction_effects, organization_id, root
            )
        elif tip.outcome == FAILED:
            effects = _planned(
                partial(deficiency_effects.plan_correction_effects, about_asset=True),
                organization_id,
                root.pk,
            )
        # The chain counts for the due time that its first check counted for, or for none.
        obligation_id = linked_obligation(organization_id, tip.pk)
        # A Passed or Failed result takes the place of a completion as Unable (UTI-3).
        completions = completion_effects.plan_check_effects(organization_id, root.pk)
        replacement_id, event_id = new_ordered_id(), new_id()

        def apply(receipt, current):
            stamp = _stamp(receipt, current, organization_id)
            row = CheckRecord.all_subjects.create(
                id=replacement_id,
                root_check=root,
                predecessor_check=tip,
                operation_id=operation_id,
                asset_id=root.asset_id,
                asset_item_id=root.asset_item_id,
                asset_item_version_id=root.asset_item_version_id,
                session=root.session,
                explanation=reason,
                client_observed_at=root.client_observed_at,
                purpose=root.purpose,
                verification_for_deficiency_id=root.verification_for_deficiency_id,
                verification_scope_revision=root.verification_scope_revision,
                **{**result.columns, "outcome": new_outcome},
                **{name: getattr(root, name) for name in PLACE},
                **stamp,
            )
            persist_link(replacement_id, obligation_id, stamp)
            CheckEvent.objects.create(
                id=event_id,
                root_check=root,
                selected_check=tip,
                event_type="CORRECTION",
                replacement_check=row,
                explanation=explanation,
                **stamp,
            )
            completion_effects.append_check_effects(
                completions,
                receipt,
                current,
                root_id=root.pk,
                event_id=event_id,
                determination_type="SUPERSEDED",
            )
            _append_effects(effects, receipt, current, organization_id, root)
            if root.session_id is not None:
                rebuild_session_projection(root.session)
            from cya.live_updates.publish import publish_asset_update

            publish_asset_update(
                organization_id=str(organization_id),
                asset_id=str(root.asset_id),
                event_id=str(event_id),
                kind="check.corrected",
            )

        changed = _effect_list(effects)
        return _audited(
            {
                "code": "CHECK_CORRECTED",
                "check_id": replacement_id,
                "root_check_id": str(root.pk),
                "supersedes_check_id": str(tip.pk),
                "outcome": new_outcome,
                "event_id": event_id,
                "event_ids": [event_id],
                "deficiency_event_ids": [effect.event_id for effect in effects],
                "deficiency_effects": changed,
            },
            apply,
            organization_id,
            {
                "event_id": event_id,
                "root_check_id": str(root.pk),
                "selected_check_id": str(tip.pk),
                "replacement_check_id": replacement_id,
                "outcome": new_outcome,
                "deficiency_event_ids": [effect.event_id for effect in effects],
                "superseded_determination_ids": [str(effect.prior.pk) for effect in completions],
            },
            now,
        )

    result = _run(
        build,
        subject=check_id,
        command_type=CORRECTION_COMMAND_TYPE,
        request={
            "check_id": check_id,
            "expected_tip_check_id": expected_tip_check_id,
            "outcome": outcome,
            "quantity": quantity,
            "measurement": measurement,
            "observed_date": observed_date,
            "explanation": explanation,
        },
        # The author is told apart under the lock, so that anyone else gets the reason (COR-2).
        authorize=_authorizer(
            organization_id, context["actor_id"], "record_check", asset_id=check_id
        ),
        organization_id=organization_id,
        operation_id=operation_id,
        **context,
    )
    _owed_after(organization_id, check_id)
    return result


def _owed_after(organization_id, check_id):
    """What a later schedule owes for the same date depends on whether this check counts (EQC-9)."""
    keep_up_to_date(organization_id, _checks(organization_id).get(pk=check_id).asset_id)


def _corrected(item, tip, given):
    """What the check says after the correction: the new value, else the one it had.

    Unable to Inspect records no value, and neither does Failed for a date that nobody could read.
    """
    if given.outcome == UNABLE or any(value is not None for value in given.values):
        return given
    if item.kind == "expiration_date" and given.outcome == FAILED:
        return given
    measured = tip.measurement_value
    return Result(
        given.outcome,
        tip.quantity,
        None if measured is None else (measured, tip.measurement_unit),
        tip.observed_date,
    )


def _append_effects(effects, receipt, current, organization_id, root):
    for effect in effects:
        deficiency_effects.append_effect(
            receipt, current, organization_id=organization_id, effect=effect, root_id=root.pk
        )


def _effect_list(effects):
    return [
        {
            "deficiency_id": effect.deficiency_id,
            "event_id": effect.event_id,
            "event_type": effect.event_type,
        }
        for effect in effects
    ]


def _may_invalidate(organization_id, actor_id, check_id):
    """Only an Administrator who sees the check, and never their own (MAZ-6, INV-5)."""
    sees = _authorizer(organization_id, actor_id, "see_equipment_checks", asset_id=check_id)

    def authorize(org):
        actor = sees(org)
        author = (
            _checks(organization_id)
            .filter(pk=check_id)
            .values_list("actor_user_id", flat=True)
            .first()
        )
        access = subjects.asset_access(actor.user)
        # With no such check an Administrator hears so from the command, and others are refused.
        if not access.may(INVALIDATION_ACTION, author_id=author or ""):
            if access.may(INVALIDATION_ACTION, author_id=""):
                raise SelfInvalidationForbidden(actor)
            raise CommandDenied(actor)
        return actor

    return authorize


def invalidate_asset_check(*, check_id, explanation, organization_id, operation_id, **context):
    """An Administrator invalidates a whole chain (INV-1 to INV-7, MAZ-6); it is not undoable.

    The problem that the check opened stays open (INV-3). One that a verification closed, or that
    a correction reported in error, opens again when it loses that support (INV-4, INV-7).
    """
    canonical_id(organization_id)
    _operation_id(operation_id)
    check_id = _id(check_id, "check_id")
    if not isinstance(explanation, str) or not explanation.strip():
        raise CheckError(
            "EXPLANATION_REQUIRED", "an invalidation needs an explanation", path="explanation"
        )
    explanation = _explanation(explanation)

    def build(actor):
        root = _root(organization_id, check_id)
        if _chain_invalidated(root):
            raise CheckError(
                "CHAIN_INVALIDATED", "the check chain is already invalidated", status=409
            )
        tip = _chain_tip(root)
        effects = _planned(deficiency_effects.plan_invalidation_effects, organization_id, root)
        completions = completion_effects.plan_check_effects(organization_id, root.pk)
        event_id = new_id()

        def apply(receipt, current):
            CheckEvent.objects.create(
                id=event_id,
                root_check=root,
                selected_check=tip,
                event_type="INVALIDATION",
                explanation=explanation,
                **_stamp(receipt, current, organization_id),
            )
            completion_effects.append_check_effects(
                completions,
                receipt,
                current,
                root_id=root.pk,
                event_id=event_id,
                determination_type="INVALIDATED",
            )
            _append_effects(effects, receipt, current, organization_id, root)
            from cya.live_updates.publish import publish_asset_update

            publish_asset_update(
                organization_id=str(organization_id),
                asset_id=str(root.asset_id),
                event_id=str(event_id),
                kind="check.invalidated",
            )

        reopened = [effect.deficiency_id for effect in effects]
        return _audited(
            {
                "code": "CHECK_CHAIN_INVALIDATED",
                "root_check_id": str(root.pk),
                "invalidation_event_id": event_id,
                "reopened_deficiency_ids": reopened,
            },
            apply,
            organization_id,
            {
                "event_id": event_id,
                "root_check_id": str(root.pk),
                "selected_check_id": str(tip.pk),
                "reopened_deficiency_ids": reopened,
                "voided_determination_ids": [str(effect.prior.pk) for effect in completions],
            },
        )

    result = _run(
        build,
        subject=check_id,
        command_type=INVALIDATION_COMMAND_TYPE,
        request={"check_id": check_id, "explanation": explanation},
        authorize=_may_invalidate(organization_id, context["actor_id"], check_id),
        organization_id=organization_id,
        operation_id=operation_id,
        **context,
    )
    _owed_after(organization_id, check_id)
    return result
