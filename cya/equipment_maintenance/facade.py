"""Public integration hooks for the Equipment maintenance module (docs/modules.md)."""


def still_visible(row, user):
    """Recheck an Equipment maintenance alert through the shared implementation."""
    return still_visible_many([row], user)[row.pk]


def still_visible_many(rows, user):
    """Recheck a batch: problems and checks by the policy of checks, the rest by the shared one."""
    from cya.equipment_maintenance import check_alerts
    from cya.equipment_maintenance.problem_subject import NOTICE_EVENTS, notices_visible
    from cya.maintenance.alerts import still_visible_many as maintenance_alerts_visible_many

    rows = list(rows)
    problems = [row for row in rows if row.event_type.startswith(NOTICE_EVENTS)]
    about_checks = [row for row in rows if row.event_type == check_alerts.EVENT]
    alerts = [
        row
        for row in rows
        if row.event_type != check_alerts.EVENT and not row.event_type.startswith(NOTICE_EVENTS)
    ]
    return {
        **{row.pk: False for row in rows},
        **maintenance_alerts_visible_many(alerts, user),
        **notices_visible(problems, user),
        **check_alerts.still_visible_many(about_checks, user),
    }


def zone_schedules(organization_id, new_zone, effective_at):
    """What a change of the agency's time zone does to the check schedules of its assets."""
    from cya.equipment_maintenance.schedule_zone import read

    return read(organization_id, new_zone, effective_at)


def home_attention(user, now):
    """Show due equipment maintenance from core Home without requiring Vehicle maintenance."""
    from cya.maintenance.home_panels import equipment_attention

    return equipment_attention(user, now)


def home_checks(user, now):
    """Show equipment that is due a check, and dates that expire, to those who check it."""
    from cya.equipment_maintenance.asset_attention import attention

    return attention(user, now)


def asset_live_authorizer(user, organization_id, asset_id):
    """Authorize the equipment asset socket through this module's public boundary."""
    from cya.equipment_maintenance.live_authorizers import asset

    return asset(user, organization_id, asset_id)
