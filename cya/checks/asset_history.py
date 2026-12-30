"""The checks of assets as they were at a moment, for a report (SPEC RPT-12, REG-6, issue #844).

An authoritative read for a page that has checked who asks. Only what was recorded by the moment
counts (§19.3).
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.db.models import F

from cya.checks.asset_links import made_before
from cya.checks.models import CheckEvent, CheckObligationLink, CheckRecord
from cya.obligations.asset_due import left_of
from cya.obligations.models import Obligation
from cya.routing.registries import registered_hooks

VALID, CORRECTED, INVALIDATED = "VALID", "CORRECTED", "INVALIDATED"


@dataclass(frozen=True)
class AssetCheck:
    """One saved result: a check, or the correction of one, which stays beside it."""

    id: str
    asset_id: str
    item_id: str
    version_id: str
    outcome: str
    quantity: int | None
    measurement: Decimal | None
    unit: str | None
    observed_date: date | None
    explanation: str | None
    verification: bool
    correction: bool
    actor_id: str
    actor_name: str
    recorded_at: datetime
    checked_at: datetime  # when the first check of its chain was made
    place: tuple  # for assets.recorded_places
    standing: str
    withdrawn: bool  # whether its chain of corrections ended in an invalidation
    due_at: datetime | None = None  # what it counts for
    late: bool = False


def asset_checks(organization_id, at, *, later=False, limit, **filters):
    """[AssetCheck] of assets, the newest first.

    More than ``limit`` stored rows, the checks and what was decided about them together, raise
    ``asset_due.TooManyRows``.

    ``later``: whether a check was corrected or invalidated is told as of now, not as of ``at``.
    ``filters`` are asset_ids, outcome, actor_id, since and until (before it), by the time that the
    result was saved.
    """
    rows = _rows(organization_id, at, **filters)
    limit = left_of(limit, rows)
    rows = list(rows.select_related("actor_user", "root_check"))
    roots = {str(row.root_check_id) for row in rows}
    decisions = CheckEvent.objects.filter(organization_id=organization_id, root_check_id__in=roots)
    if not later:
        decisions = decisions.filter(recorded_at__lte=at)
    limit = left_of(limit, decisions)
    kinds = {"CORRECTION": CORRECTED, "INVALIDATION": INVALIDATED}
    standing, withdrawn = {}, set()
    for root_id, pk, kind in decisions.values_list(
        "root_check_id", "selected_check_id", "event_type"
    ):
        standing[str(pk)] = kinds[kind]
        if kind == "INVALIDATION":
            withdrawn.add(str(root_id))
    counts_for = _counts_for(organization_id, roots, at, limit)
    found = []
    for row in rows:
        due_at, grace_at = counts_for.get(str(row.root_check_id), (None, None))
        checked_at = row.root_check.recorded_at
        found.append(
            AssetCheck(
                str(row.pk),
                str(row.asset_id),
                str(row.asset_item_id),
                str(row.asset_item_version_id),
                row.outcome,
                row.quantity,
                row.measurement_value,
                row.measurement_unit,
                row.observed_date,
                row.explanation,
                row.purpose == "VERIFICATION",
                row.predecessor_check_id is not None,
                str(row.actor_user_id),
                row.actor_user.display_name,
                row.recorded_at,
                checked_at,
                (
                    str(row.asset_id),
                    row.place_kind,
                    row.place_location_id,
                    row.place_vehicle_id,
                    row.place_name,
                ),
                standing.get(str(row.pk), VALID),
                str(row.root_check_id) in withdrawn,
                due_at,
                grace_at is not None and checked_at > grace_at,
            )
        )
    return found


def _rows(organization_id, at, *, asset_ids=None, outcome="", actor_id="", since=None, until=None):
    rows = CheckRecord.all_subjects.filter(
        organization_id=organization_id, asset_id__isnull=False, recorded_at__lte=at
    )
    if asset_ids is not None:
        rows = rows.filter(asset_id__in=asset_ids)
    if outcome:
        rows = rows.filter(outcome=outcome)
    if actor_id:
        rows = rows.filter(actor_user_id=actor_id)
    if since is not None:
        rows = rows.filter(recorded_at__gte=since)
    if until is not None:
        rows = rows.filter(recorded_at__lt=until)
    return rows.order_by("-recorded_at", "-id")


def _counts_for(organization_id, root_ids, at, limit):
    """{first check id: (due at, on time until)} of the due times that these checks count for."""
    found = {}
    for root_id, due_at, grace_at in CheckObligationLink.objects.filter(
        organization_id=organization_id, check_record__root_check_id__in=root_ids
    ).values_list("check_record__root_check_id", "obligation__due_at", "obligation__grace_at"):
        found[str(root_id)] = due_at, grace_at
    alone = CheckRecord.all_subjects.filter(
        organization_id=organization_id, asset_id__isnull=False, pk__in=root_ids - set(found)
    ).values_list("asset_id", "recorded_at")
    alone = list(alone)
    if not alone:
        return found
    # One that was made before its obligation existed counts by its time (``made_before``).
    first, last = min(made_at for _id, made_at in alone), max(made_at for _id, made_at in alone)
    rows = Obligation.all_subjects.filter(
        organization_id=organization_id,
        asset_id__in={asset_id for asset_id, _made_at in alone},
        early_at__lte=last,
        recorded_at__gt=first,
        recorded_at__lte=at,
    ).filter(recorded_at__gt=F("early_at"))
    left_of(limit, rows)
    late = {str(row.pk): row for row in rows}
    if late:
        limits = registered_hooks("ASSET_PROBLEMS")["limits"](organization_id, late.values(), at=at)
        for root_id, pk in made_before(organization_id, late.values(), limits, at=at).items():
            row = late[str(pk)]
            found.setdefault(str(root_id), (row.due_at, row.grace_at))
    return found
