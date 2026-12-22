"""Ambulance checks' part of the system administrator's troubleshooting reads.

These run inside `cya.routing.troubleshoot_read.agency_reader`, on a read-only agency connection,
so each returns plain lists and dicts and never an unevaluated queryset. Every query keeps its
`organization_id` filter. Core reaches them through the TROUBLESHOOT_SECTIONS hook.
"""

from cya.routing.troubleshoot_read import CONFIG_LIMIT, HISTORY_LIMIT, _rows


def configuration(organization_id, core_keys):
    """The agency configuration: core's keys, then the Ambulance checks keys.

    `core_keys` returns core's part. It is called after the checklist versions are read and before
    the other Ambulance checks keys, which is where those queries ran in the one function.
    """
    from cya.checklists.models import ChecklistPublication, ChecklistTemplate, ChecklistVersion
    from cya.deficiencies.models import (
        DeficiencyAcknowledgementRule,
        DeficiencyAgeRule,
        DeficiencyCategory,
        DeficiencySeverity,
    )
    from cya.inspections.models import SessionResumeLimit
    from cya.operations.models import VehicleAssignmentLimit
    from cya.schedules.models import ScheduleRule

    org = {"organization_id": organization_id}
    versions = _rows(
        ChecklistVersion.objects.filter(**org).order_by("-created_at", "-id"),
        "id",
        "template_id",
        "revision",
        "created_at",
        limit=CONFIG_LIMIT,
    )
    published = dict(
        ChecklistPublication.objects.filter(
            **org, checklist_version_id__in=[row["id"] for row in versions]
        ).values_list("checklist_version_id", "effective_at")
    )
    for row in versions:
        row["published_effective_at"] = published.get(row["id"])
    return {
        **core_keys(),
        "categories": _rows(
            DeficiencyCategory.objects.filter(**org).order_by("label", "-revision"),
            "stable_category_id",
            "revision",
            "label",
            "supply_related",
            "vehicle_related",
            "effective_at",
            limit=CONFIG_LIMIT,
        ),
        "severities": _rows(
            DeficiencySeverity.objects.filter(**org).order_by("rank", "-revision"),
            "code",
            "revision",
            "label",
            "rank",
            "active",
            "effective_at",
            limit=CONFIG_LIMIT,
        ),
        "age_rule": DeficiencyAgeRule.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "age_thresholds_days", "long_running_age_days", "recorded_at")
        .first(),
        "acknowledgement_rule": DeficiencyAcknowledgementRule.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "maximum_days", "recorded_at")
        .first(),
        "schedule_rules": _rows(
            ScheduleRule.objects.filter(**org).order_by("slot", "-revision"),
            "slot",
            "revision",
            "zone",
            "wall_time",
            "recurrence",
            "interval_days",
            "anchor_date",
            "early_seconds",
            "grace_seconds",
            "effective_at",
            limit=CONFIG_LIMIT,
        ),
        "templates": _rows(
            ChecklistTemplate.objects.filter(**org).order_by("label", "id"),
            "id",
            "label",
            "key",
            "active",
            "vehicle_id",
            "precedence",
            limit=CONFIG_LIMIT,
        ),
        "versions": versions,
        "resume_limit": SessionResumeLimit.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "hours")
        .first(),
        "assignment_limit": VehicleAssignmentLimit.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "max_hours")
        .first(),
    }


def vehicle(organization_id, vehicle_id):
    """One vehicle and its recent history; None if the agency has no such vehicle."""
    from cya.checklists.models import Vehicle
    from cya.checks.models import CheckRecord
    from cya.deficiencies.models import Deficiency, DeficiencyProjection
    from cya.inspections.models import SessionProjection
    from cya.odometer.models import OdometerEntry
    from cya.operations.models import VehicleAssignmentEvent, VehicleStatusEvent

    org = {"organization_id": organization_id}
    row = (
        Vehicle.objects.filter(**org, pk=vehicle_id)
        .values("id", "number", "display_name", "active", "key")
        .first()
    )
    if row is None:
        return None
    mine = {**org, "vehicle_id": vehicle_id}
    deficiencies = _rows(
        Deficiency.objects.filter(**mine).order_by("-reported_at", "-id"),
        "id",
        "reported_at",
        "category_version__label",
        "severity_version__code",
        limit=HISTORY_LIMIT,
    )
    states = dict(
        DeficiencyProjection.objects.filter(
            **org, deficiency_id__in=[d["id"] for d in deficiencies]
        ).values_list("deficiency_id", "status")
    )
    for deficiency in deficiencies:
        deficiency["status"] = states.get(deficiency["id"])
    return {
        "vehicle": row,
        "checks": _rows(
            CheckRecord.objects.filter(**mine).order_by("-performed_at", "-id"),
            "id",
            "outcome",
            "purpose",
            "session_id",
            "performed_at",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
        "sessions": _rows(
            SessionProjection.objects.filter(**org, session__vehicle_id=vehicle_id).order_by(
                "-session__opened_at", "-id"
            ),
            "session_id",
            "state",
            "session__opened_at",
            "last_activity_at",
            "ends_at",
            limit=HISTORY_LIMIT,
        ),
        "deficiencies": deficiencies,
        "status_events": _rows(
            VehicleStatusEvent.objects.filter(**mine).order_by("-sequence"),
            "sequence",
            "status",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
        "assignment_events": _rows(
            VehicleAssignmentEvent.objects.filter(**mine).order_by("-sequence"),
            "sequence",
            "action",
            "source",
            "ends_at",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
        "odometer": _rows(
            OdometerEntry.objects.filter(**mine).order_by("-performed_at", "-id"),
            "value",
            "unit",
            "anomaly_confirmed",
            "performed_at",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
    }


def vehicle_ids_by_name(organization_id, names):
    """The ids of the vehicles named, each by its number or its VIN, or None unless all match.

    Each name must match exactly one vehicle: its number (case ignored) or its VIN. A name that
    matches no vehicle, or more than one (a number shared by two vehicles), is a refusal. Used only
    inside an audited open: no labels are returned.
    """
    from django.db.models import Q

    from cya.checklists.models import Vehicle

    ids = []
    for name in names:
        rows = list(
            Vehicle.objects.filter(organization_id=organization_id)
            .filter(Q(number__iexact=name) | Q(key=name.upper()))
            .values_list("id", flat=True)[:2]
        )
        if len(rows) != 1:
            return None
        if str(rows[0]) not in ids:
            ids.append(str(rows[0]))
    return ids
