"""The assets that need someone now, for Home and for a vehicle's page (EQC-10, EQC-16, MAL-2)."""

from django.urls import reverse

from cya.equipment_maintenance.asset_states import asset_states
from cya.maintenance import assets
from cya.maintenance.check_policy import check_access

MAX_ROWS = 5  # of each kind, as the other sections of Home


def attention(user, now):
    """Due and overdue checks, and expiring and expired dates, for users with *check equipment*.

    One entry for each asset and due time with the items left, never one for each item. This is
    independent of the due maintenance rules, which are for users with *view*.
    """
    due, dates = [], []
    if check_access(user).may("record_check"):
        organization_id = str(user.organization_id)
        subjects = assets.asset_subjects(organization_id, active_only=True)
        states = asset_states(organization_id, subjects, now)
        for subject in subjects:
            row = {
                "asset": subject.display_name,
                "url": reverse("equipment-asset-check", args=[subject.pk]),
            }
            due += [{**row, "due": each} for each in states[subject.pk].due]
            dates += [{**row, "date": each} for each in states[subject.pk].dates]
    due.sort(key=lambda row: (not row["due"].overdue, row["due"].due_at))
    dates.sort(key=lambda row: row["date"].on)
    return {
        "key": "equipment_checks",
        "title": "Equipment maintenance checks",
        "due_rows": due[:MAX_ROWS],
        "due_total": len(due),
        "date_rows": dates[:MAX_ROWS],
        "date_total": len(dates),
    }


def on_vehicle(user, vehicle_id, now):
    """The assets on the vehicle with the state of their checks; None for who may not see them.

    For the page of the vehicle only. They are no part of its inspection, problems or readiness.
    """
    if not check_access(user).may("see_equipment_checks"):
        return None
    organization_id = str(user.organization_id)
    subjects = {
        subject.pk: subject for subject in assets.asset_subjects(organization_id, active_only=True)
    }
    # A place that the person may not see names no vehicle here (EQA-4).
    here = [
        subjects[pk]
        for pk, record in assets.asset_contexts(user, subjects).items()
        if record.place_vehicle_id == str(vehicle_id)
    ]
    here.sort(key=lambda subject: subject.asset_tag)
    states = asset_states(organization_id, here, now)
    return {
        "template": "equipment_maintenance/_vehicle_assets.html",
        "rows": [{"asset": subject, "checks": states[subject.pk]} for subject in here],
    }
